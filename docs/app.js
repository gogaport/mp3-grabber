(() => {
  const STORAGE_API_KEY = "mp3_grabber_api_base";

  const state = {
    mode: "audio", // "audio" | "video"
    apiBase: resolveInitialApiBase(),
    audioData: null,
    collectionData: null,
    collectionAbort: null,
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
      ? "Ссылка на трек/плейлист или «Исполнитель – Название»..."
      : "Вставьте ссылку на видео YouTube (youtube.com или youtu.be)...";

    els.supportedServices.innerHTML = isAudio
      ? "<span>Spotify</span><span>Яндекс Музыка</span><span>YouTube Music</span><span>SoundCloud</span><span>Apple Music</span><span>Deezer</span>"
      : "<span>YouTube MP4</span><span>Full HD · 1080p</span><span>2K · 1440p</span><span>4K · 2160p</span>";

    showError("");
    els.audioResult.classList.toggle("hidden", !isAudio || !state.audioData);
    els.collectionResult.classList.toggle("hidden", !isAudio || !state.collectionData);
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
    state.collectionData = null;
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
    els.collectionResult.classList.add("hidden");
    els.videoResult.classList.add("hidden");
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
    if (state.collectionAbort) {
      state.collectionAbort.abort();
      state.collectionAbort = null;
    }
    state.collectionData = data;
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

      row.append(check, num, main, dur, st, dlBtn);
      els.colTrackList.appendChild(row);
    });

    updateCollectionSelectedButton();
    els.audioResult.classList.add("hidden");
    els.videoResult.classList.add("hidden");
    els.collectionResult.classList.remove("hidden");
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
    els.collectionResult.classList.add("hidden");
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
      showError(
        state.mode === "video"
          ? "Вставьте ссылку на видео с YouTube."
          : "Вставьте ссылку или введите название трека."
      );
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
      } else if (data.kind === "collection") {
        renderCollectionResult(data);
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

  els.colCancelBtn.addEventListener("click", () => {
    if (state.collectionAbort) {
      state.collectionAbort.abort();
    }
  });

  els.colDownloadZipBtn.addEventListener("click", async () => {
    const data = state.collectionData;
    if (!data || state.collectionAbort) return;

    const checks = Array.from(els.colTrackList.querySelectorAll(".col-track-check"));
    const selectedIndices = checks
      .filter((c) => c.checked)
      .map((c) => Number(c.dataset.index));
    if (selectedIndices.length === 0) return;

    const controller = new AbortController();
    state.collectionAbort = controller;
    const bitrate = els.colBitrateSelect.value || "320";
    const total = selectedIndices.length;

    els.colDownloadZipBtn.disabled = true;
    els.colDownloadZipBtn.querySelector(".spinner").classList.remove("hidden");
    els.colDownloadZipBtn.querySelector(".btn-label").textContent = "Скачиваем...";
    els.colCancelBtn.classList.remove("hidden");
    els.colProgressWrap.classList.remove("hidden");
    els.colProgressFill.style.width = "2%";
    setStatus(els.colStatus, "");

    const orderedResults = new Array(total);
    let failedCount = 0;
    let doneCount = 0;
    let nextCursor = 0;
    const CONCURRENCY = Math.min(2, total);

    async function worker() {
      while (true) {
        if (controller.signal.aborted) break;
        const pos = nextCursor++;
        if (pos >= total) break;

        const idx = selectedIndices[pos];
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
          orderedResults[pos] = { name: filename, bytes };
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
          failedCount += 1;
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
    const downloadedFiles = orderedResults.filter(Boolean);

    const wasAborted = controller.signal.aborted;
    state.collectionAbort = null;
    els.colDownloadZipBtn.querySelector(".spinner").classList.add("hidden");
    els.colCancelBtn.classList.add("hidden");
    updateCollectionSelectedButton();

    if (downloadedFiles.length > 0) {
      els.colProgressText.textContent = `Собираем ZIP-архив (${downloadedFiles.length} MP3)...`;
      const zipBlob = buildStoreZip(downloadedFiles);
      const zipName = `${sanitizeDisplayFilename(data.title || "playlist")}.zip`;
      triggerBrowserDownload(zipBlob, zipName);
      const suffix = failedCount > 0 ? ` (не удалось скачать: ${failedCount})` : "";
      const prefix = wasAborted ? "Остановлено — сохранено" : "Готово";
      setStatus(els.colStatus, `${prefix}: ${zipName} — ${pluralTracks(downloadedFiles.length)}${suffix}`, "ok");
      els.colProgressText.textContent = `Готово: ${downloadedFiles.length} из ${total}`;
    } else if (wasAborted) {
      setStatus(els.colStatus, "Выгрузка остановлена.", "");
    } else {
      setStatus(els.colStatus, "Не удалось скачать выбранные треки.", "err");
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
