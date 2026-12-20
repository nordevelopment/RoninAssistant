import { requireEl } from "../../core/dom.js";

const PLAYBACK_RATES = [1, 1.25, 1.5, 2, 0.8];
// Piper is the only TTS engine; the backend contract still carries an explicit provider id.
const TTS_PROVIDER = "piper";
const STAGE_ORDER = ["ingesting", "planning", "scripting", "fact_checking", "synthesizing", "mastering"];
const STYLE_LABELS = {
  simple: "in plain words",
  deep: "deep dive",
  debate: "two-sided debate",
};

function formatClock(seconds) {
  const safe = Math.max(0, Math.floor(Number(seconds) || 0));
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

function formatEpisodeDate(ts) {
  if (!ts) return "";
  try {
    return new Intl.DateTimeFormat("en-US", {
      day: "numeric",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
    }).format(new Date(ts * 1000));
  } catch {
    return "";
  }
}

function pickDefaultVoice(voices, preferredGender, fallbackIndex = 0) {
  if (!Array.isArray(voices) || voices.length === 0) return "";
  const match = voices.find((v) => v.gender === preferredGender);
  if (match) return match.id;
  return (voices[fallbackIndex] || voices[0]).id;
}

export function createPodcastsView({
  root,
  state,
  sendCommand,
  onShowGlobalError,
}) {
  const errorBanner = requireEl(root, "#podcast-error-banner");
  const errorText = requireEl(root, "#podcast-error-text");
  const errorCloseBtn = requireEl(root, "#podcast-error-close");

  const dropzone = requireEl(root, "#podcast-dropzone");
  const fileInput = requireEl(root, "#podcast-file-input");
  const filesList = requireEl(root, "#podcast-files-list");
  const topicInput = requireEl(root, "#podcast-topic-input");
  const durationGroup = requireEl(root, "#podcast-duration-group");
  const styleGroup = requireEl(root, "#podcast-style-group");

  const hostAVoiceSelect = requireEl(root, "#host-a-voice-select");
  const hostBVoiceSelect = requireEl(root, "#host-b-voice-select");
  const hostANameInput = requireEl(root, "#host-a-name-input");
  const hostBNameInput = requireEl(root, "#host-b-name-input");
  const hostAPreviewBtn = requireEl(root, "#host-a-preview-btn");
  const hostBPreviewBtn = requireEl(root, "#host-b-preview-btn");
  const swapHostsBtn = requireEl(root, "#podcast-swap-hosts-btn");

  const langSelect = requireEl(root, "#podcast-lang-select");
  const speedRange = requireEl(root, "#podcast-speed-range");
  const speedValue = requireEl(root, "#podcast-speed-value");
  const factCheckCheckbox = requireEl(root, "#podcast-factcheck-checkbox");
  const generateBtn = requireEl(root, "#podcast-generate-btn");
  const cancelBtn = requireEl(root, "#podcast-cancel-btn");

  const historyCount = requireEl(root, "#podcast-history-count");
  const historyEmpty = requireEl(root, "#podcast-history-empty");
  const historyList = requireEl(root, "#podcast-history-list");

  const emptyState = requireEl(root, "#podcast-empty-state");
  const progressPanel = requireEl(root, "#podcast-progress-panel");
  const progressTitle = requireEl(root, "#podcast-progress-title");
  const progressPct = requireEl(root, "#podcast-progress-pct");
  const progressFill = requireEl(root, "#podcast-progress-fill");
  const progressDetail = requireEl(root, "#podcast-progress-detail");
  const stageSteps = Array.from(root.querySelectorAll("#podcast-stage-steps li"));

  const episodeView = requireEl(root, "#podcast-episode-view");
  const episodeTitle = requireEl(root, "#episode-title");
  const episodeMeta = requireEl(root, "#episode-meta");
  const episodeErrorCard = requireEl(root, "#episode-error-card");
  const episodeErrorMessage = requireEl(root, "#episode-error-message");
  const playerCard = requireEl(root, "#episode-player-card");
  const audioEl = requireEl(root, "#podcast-audio");
  const sampleAudioEl = requireEl(root, "#podcast-sample-audio");
  const playBtn = requireEl(root, "#player-play-btn");
  const iconPlay = requireEl(root, "#player-icon-play");
  const iconPause = requireEl(root, "#player-icon-pause");
  const playerHostALabel = requireEl(root, "#player-host-a-label");
  const playerHostBLabel = requireEl(root, "#player-host-b-label");
  const timelineEl = requireEl(root, "#player-timeline");
  const trackAEl = requireEl(root, "#timeline-track-a");
  const trackBEl = requireEl(root, "#timeline-track-b");
  const playheadEl = requireEl(root, "#timeline-playhead");
  const currentTimeEl = requireEl(root, "#player-current-time");
  const totalTimeEl = requireEl(root, "#player-total-time");
  const rateBtn = requireEl(root, "#player-rate-btn");

  const downloadBtn = requireEl(root, "#episode-download-btn");
  const openFolderBtn = requireEl(root, "#episode-open-folder-btn");
  const deleteBtn = requireEl(root, "#episode-delete-btn");
  const factcheckNote = requireEl(root, "#episode-factcheck-note");
  const transcriptEl = requireEl(root, "#episode-transcript");
  const omittedBox = requireEl(root, "#episode-omitted-box");
  const omittedList = requireEl(root, "#episode-omitted-list");

  let selectedDuration = "10m";
  let selectedStyle = "simple";
  let uploadedFiles = [];
  let catalog = null;
  let activeEpisode = null;
  let activeTurnIndex = -1;
  let rateIndex = 0;
  let isScrubbing = false;
  let lastSavedProgressAt = 0;
  let voicesLoaded = false;

  function showError(message) {
    errorText.textContent = message || "Podcast error";
    errorBanner.hidden = false;
  }

  function hideError() {
    errorBanner.hidden = true;
    errorText.textContent = "";
  }

  function populateVoiceSelect(selectEl, providerId, preferredGender, fallbackIdx = 0) {
    const prevValue = selectEl.value;
    const provider = catalog?.providers?.[providerId];
    const voices = provider?.voices || [];
    selectEl.innerHTML = "";

    if (voices.length === 0) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = provider?.reason || "No voices available";
      selectEl.appendChild(opt);
      selectEl.disabled = true;
      return;
    }

    selectEl.disabled = false;
    for (const voice of voices) {
      const opt = document.createElement("option");
      opt.value = voice.id;
      opt.textContent = voice.hint ? `${voice.label} (${voice.hint})` : voice.label;
      selectEl.appendChild(opt);
    }

    if (prevValue && voices.some((v) => v.id === prevValue)) {
      selectEl.value = prevValue;
    } else {
      selectEl.value = pickDefaultVoice(voices, preferredGender, fallbackIdx);
    }
  }

  async function loadVoicesCatalog(force = false) {
    if (voicesLoaded && !force) return;
    try {
      const resp = await fetch("/api/podcasts/voices");
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      catalog = await resp.json();
      voicesLoaded = true;

      populateVoiceSelect(hostAVoiceSelect, TTS_PROVIDER, "female", 0);
      populateVoiceSelect(hostBVoiceSelect, TTS_PROVIDER, "male", 1);

      // Without the engine selector the voice dropdown is the only place a reason would appear, and it truncates.
      const providerInfo = catalog.providers?.[TTS_PROVIDER];
      if (!catalog.ffmpeg_available) {
        showError("ffmpeg was not found in PATH. Audio mixing is unavailable without ffmpeg.");
      } else if (!providerInfo?.available) {
        showError(`Piper TTS is unavailable: ${providerInfo?.reason || "engine not found in directory"}`);
      }
    } catch (err) {
      showError(`Failed to load voice catalog: ${err.message}`);
    }
  }

  function renderUploadedFiles() {
    filesList.innerHTML = "";
    filesList.hidden = uploadedFiles.length === 0;
    for (const file of uploadedFiles) {
      const li = document.createElement("li");
      li.className = "podcast-file-chip";

      const nameSpan = document.createElement("span");
      nameSpan.className = "podcast-file-chip-name";
      nameSpan.textContent = file.label;
      nameSpan.title = `${file.label} (${file.char_count} chars)`;

      const removeBtn = document.createElement("button");
      removeBtn.className = "podcast-file-chip-remove";
      removeBtn.type = "button";
      removeBtn.dataset.uploadId = file.id;
      removeBtn.setAttribute("aria-label", `Remove file ${file.label}`);
      removeBtn.textContent = "×";

      li.append(nameSpan, removeBtn);
      filesList.appendChild(li);
    }
  }

  async function handleFileUpload(fileList) {
    const incoming = Array.from(fileList || []);
    if (incoming.length === 0) return;
    if (uploadedFiles.length + incoming.length > 10) {
      showError("You can attach up to 10 files per episode.");
      return;
    }
    hideError();

    const formData = new FormData();
    for (const file of incoming) {
      formData.append("files", file);
    }

    dropzone.classList.add("is-dragover");
    try {
      const resp = await fetch("/api/podcasts/sources/upload", {
        method: "POST",
        body: formData,
      });
      const payload = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        throw new Error(payload.detail || `Upload failed (HTTP ${resp.status})`);
      }
      uploadedFiles = uploadedFiles.concat(payload.files || []);
      renderUploadedFiles();
    } catch (err) {
      showError(err.message || "Failed to upload files.");
    } finally {
      dropzone.classList.remove("is-dragover");
      fileInput.value = "";
    }
  }

  async function previewVoice(providerId, voiceId, buttonEl) {
    if (!voiceId) return;
    hideError();
    buttonEl.classList.add("is-loading");
    buttonEl.disabled = true;
    try {
      const resp = await fetch("/api/podcasts/voice-sample", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          provider: providerId,
          voice: voiceId,
          speed: Number(speedRange.value) || 1.05,
          lang: langSelect.value === "en" ? "en" : "ru",
        }),
      });
      const payload = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        throw new Error(payload.detail || `Voice sample failed (HTTP ${resp.status})`);
      }
      sampleAudioEl.pause();
      sampleAudioEl.src = payload.url;
      await sampleAudioEl.play();
    } catch (err) {
      showError(err.message || "Failed to play voice sample.");
    } finally {
      buttonEl.classList.remove("is-loading");
      buttonEl.disabled = false;
    }
  }

  function renderHistory() {
    const items = state.podcasts || [];
    historyCount.textContent = String(items.length);
    historyEmpty.hidden = items.length > 0;
    historyList.innerHTML = "";

    for (const ep of items) {
      const li = document.createElement("li");
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `history-item-btn${activeEpisode && activeEpisode.id === ep.id ? " is-active" : ""}`;
      btn.dataset.podcastId = ep.id;

      const title = document.createElement("div");
      title.className = "history-item-title";
      title.textContent = ep.title || "New Podcast";

      const meta = document.createElement("div");
      meta.className = "history-item-meta";
      const leftText = document.createElement("span");
      const durText = ep.duration_s > 0 ? `${formatClock(ep.duration_s)}, ` : "";
      leftText.textContent = `${durText}${formatEpisodeDate(ep.created_at)}`;
      meta.appendChild(leftText);

      if (ep.status !== "completed") {
        const badge = document.createElement("span");
        badge.className = `history-status-badge history-status-${ep.status}`;
        badge.textContent =
          ep.status === "running"
            ? "generating..."
            : ep.status === "cancelled"
              ? "cancelled"
              : "error";
        meta.appendChild(badge);
      }

      btn.append(title, meta);

      if (ep.status === "completed" && ep.duration_s > 0) {
        const pct = Math.max(0, Math.min(100, (Number(ep.last_position_s || 0) / ep.duration_s) * 100));
        const track = document.createElement("div");
        track.className = "history-progress-track";
        const fill = document.createElement("div");
        fill.className = "history-progress-fill";
        fill.style.setProperty("--progress-pct", `${pct.toFixed(1)}%`);
        track.appendChild(fill);
        btn.appendChild(track);
      }

      li.appendChild(btn);
      historyList.appendChild(li);
    }
  }

  function renderProgressPanel(titleText, stage, detail, progress) {
    emptyState.hidden = true;
    progressPanel.hidden = false;
    progressTitle.textContent = titleText || "New Episode";
    const pct = Math.round(Math.max(0, Math.min(1, Number(progress) || 0)) * 100);
    progressPct.textContent = `${pct}%`;
    progressFill.style.setProperty("--progress-pct", `${pct}%`);
    progressDetail.textContent = detail || "Processing...";

    const activeIdx = STAGE_ORDER.indexOf(stage);
    for (const stepEl of stageSteps) {
      const idx = STAGE_ORDER.indexOf(stepEl.dataset.stage || "");
      stepEl.classList.toggle("is-done", activeIdx > idx && idx >= 0);
      stepEl.classList.toggle("is-current", idx === activeIdx);
    }
  }

  function updatePlayheadVisual(currentS, totalS) {
    const pct = totalS > 0 ? Math.max(0, Math.min(100, (currentS / totalS) * 100)) : 0;
    playheadEl.style.setProperty("--playhead-pct", `${pct.toFixed(2)}%`);
    timelineEl.setAttribute("aria-valuenow", String(Math.round(pct)));
    currentTimeEl.textContent = formatClock(currentS);
    totalTimeEl.textContent = formatClock(totalS);
  }

  function highlightActiveTurn(currentS) {
    if (!activeEpisode || !Array.isArray(activeEpisode.turns) || activeEpisode.turns.length === 0) {
      return;
    }
    let found = -1;
    for (let i = 0; i < activeEpisode.turns.length; i += 1) {
      const t = activeEpisode.turns[i];
      if (currentS >= t.start_s - 0.08 && currentS <= t.end_s + 0.35) {
        found = i;
        break;
      }
    }
    if (found === activeTurnIndex) return;
    activeTurnIndex = found;

    const turnEls = transcriptEl.querySelectorAll(".transcript-turn");
    turnEls.forEach((el, idx) => {
      el.classList.toggle("is-active", idx === found);
    });
    const segEls = timelineEl.querySelectorAll(".timeline-segment");
    segEls.forEach((el) => {
      el.classList.toggle("is-active", Number(el.dataset.turnIndex) === found);
    });

    if (found >= 0 && turnEls[found] && !audioEl.paused) {
      turnEls[found].scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
  }

  function renderEpisode(episode) {
    activeEpisode = episode;
    activeTurnIndex = -1;

    if (!episode) {
      episodeView.hidden = true;
      emptyState.hidden = Boolean(state.runningPodcastId);
      renderHistory();
      return;
    }

    emptyState.hidden = true;
    if (episode.status !== "running") {
      progressPanel.hidden = true;
    }
    episodeView.hidden = false;

    episodeTitle.textContent = episode.title || "New Podcast";
    const hostAName = episode.host_a?.name || "Host A";
    const hostBName = episode.host_b?.name || "Host B";
    const styleLabel = STYLE_LABELS[episode.style] || episode.style;
    const parts = [
      `Hosted by ${hostAName} & ${hostBName}, ${styleLabel}.`,
      formatEpisodeDate(episode.created_at),
    ];
    if (episode.source_summary) {
      parts.push(`Based on: ${episode.source_summary}.`);
    }
    episodeMeta.textContent = parts.filter(Boolean).join(" ");

    playerHostALabel.textContent = hostAName;
    playerHostBLabel.textContent = hostBName;

    const hasError = episode.status === "error" || episode.status === "cancelled";
    episodeErrorCard.hidden = !hasError;
    episodeErrorMessage.textContent = episode.error || "";

    const playable = Boolean(episode.has_audio && episode.audio_url);
    playerCard.hidden = !playable;
    downloadBtn.hidden = !playable;
    openFolderBtn.hidden = !playable;

    if (playable) {
      const targetSrc = `${episode.audio_url}?v=${Math.floor(episode.updated_at || 0)}`;
      if (audioEl.dataset.episodeId !== episode.id) {
        audioEl.pause();
        audioEl.dataset.episodeId = episode.id;
        audioEl.src = targetSrc;
        audioEl.playbackRate = PLAYBACK_RATES[rateIndex];
        const resumeAt = Number(episode.last_position_s || 0);
        if (resumeAt > 1 && resumeAt < (episode.duration_s || 0) - 2) {
          audioEl.addEventListener(
            "loadedmetadata",
            () => {
              audioEl.currentTime = resumeAt;
              updatePlayheadVisual(resumeAt, audioEl.duration || episode.duration_s);
              highlightActiveTurn(resumeAt);
            },
            { once: true }
          );
        }
      }
      downloadBtn.href = episode.download_url;
      updatePlayheadVisual(Number(episode.last_position_s || 0), Number(episode.duration_s || 0));
    } else {
      audioEl.pause();
      audioEl.removeAttribute("src");
      audioEl.dataset.episodeId = "";
    }

    syncPlayButtonIcon();

    // Render dual-track speaker segments
    trackAEl.innerHTML = "";
    trackBEl.innerHTML = "";
    const totalDur = Math.max(0.1, Number(episode.duration_s || 0));
    const turns = Array.isArray(episode.turns) ? episode.turns : [];

    for (const turn of turns) {
      const leftPct = Math.max(0, Math.min(100, (turn.start_s / totalDur) * 100));
      const widthPct = Math.max(0.4, Math.min(100 - leftPct, ((turn.end_s - turn.start_s) / totalDur) * 100));
      const seg = document.createElement("span");
      seg.className = `timeline-segment ${turn.speaker === "b" ? "timeline-segment-b" : "timeline-segment-a"}`;
      seg.dataset.turnIndex = String(turn.index);
      seg.style.setProperty("--segment-left", `${leftPct.toFixed(2)}%`);
      seg.style.setProperty("--segment-width", `${widthPct.toFixed(2)}%`);
      (turn.speaker === "b" ? trackBEl : trackAEl).appendChild(seg);
    }

    // Fact-check badge
    const corrections = Number(episode.corrections_count || 0);
    if (corrections > 0) {
      factcheckNote.textContent = `Fact-check against sources corrected ${corrections} item${corrections === 1 ? "" : "s"}.`;
      factcheckNote.hidden = false;
    } else {
      factcheckNote.hidden = true;
    }

    // Interactive transcript
    transcriptEl.innerHTML = "";
    for (const turn of turns) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `transcript-turn${turn.speaker === "b" ? " is-speaker-b" : ""}`;
      btn.dataset.startS = String(turn.start_s || 0);

      const speaker = document.createElement("span");
      speaker.className = `transcript-speaker ${turn.speaker === "b" ? "speaker-b" : "speaker-a"}`;
      speaker.textContent = turn.speaker_name || (turn.speaker === "b" ? hostBName : hostAName);

      const text = document.createElement("span");
      text.className = "transcript-text";
      text.textContent = turn.text;

      const time = document.createElement("span");
      time.className = "transcript-time";
      time.textContent = formatClock(turn.start_s);

      btn.append(speaker, text, time);
      transcriptEl.appendChild(btn);
    }

    // Omitted notes
    const omitted = Array.isArray(episode.omitted_notes) ? episode.omitted_notes : [];
    omittedList.innerHTML = "";
    omittedBox.hidden = omitted.length === 0;
    for (const note of omitted) {
      const li = document.createElement("li");
      li.textContent = note;
      omittedList.appendChild(li);
    }

    renderHistory();
  }

  function syncPlayButtonIcon() {
    const playing = !audioEl.paused && !audioEl.ended;
    iconPlay.hidden = playing;
    iconPause.hidden = !playing;
  }

  function seekFromClientX(clientX) {
    const duration = audioEl.duration || activeEpisode?.duration_s || 0;
    if (!duration || !Number.isFinite(duration)) return;
    const rect = timelineEl.getBoundingClientRect();
    const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / Math.max(1, rect.width)));
    const target = ratio * duration;
    audioEl.currentTime = target;
    updatePlayheadVisual(target, duration);
    highlightActiveTurn(target);
  }

  function syncControls() {
    const running = Boolean(state.runningPodcastId);
    const offline = !state.connected;
    generateBtn.hidden = running;
    generateBtn.disabled = offline || running;
    cancelBtn.hidden = !running;
    cancelBtn.disabled = offline;
    deleteBtn.disabled = offline || (activeEpisode && activeEpisode.id === state.runningPodcastId);
  }

  function submitPodcast() {
    hideError();
    const topic = topicInput.value.trim();
    if (!topic && uploadedFiles.length === 0) {
      showError("Enter a topic, URL, or attach a source file.");
      return;
    }
    if (!hostAVoiceSelect.value || !hostBVoiceSelect.value) {
      showError("Select voices for both hosts.");
      return;
    }

    const speed = Number(speedRange.value) || 1.05;
    sendCommand({
      type: "start_podcast",
      topic,
      upload_ids: uploadedFiles.map((f) => f.id),
      duration_preset: selectedDuration,
      style: selectedStyle,
      language: langSelect.value,
      fact_check: factCheckCheckbox.checked,
      host_a: {
        name: hostANameInput.value.trim() || "Lyra",
        role: "explains",
        provider: TTS_PROVIDER,
        voice: hostAVoiceSelect.value,
        speed,
      },
      host_b: {
        name: hostBNameInput.value.trim() || "Patrick",
        role: "asks",
        provider: TTS_PROVIDER,
        voice: hostBVoiceSelect.value,
        speed,
      },
    });
  }

  // Event bindings
  errorCloseBtn.addEventListener("click", hideError);

  dropzone.addEventListener("click", () => fileInput.click());
  dropzone.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      fileInput.click();
    }
  });
  dropzone.addEventListener("dragover", (e) => {
    e.preventDefault();
    dropzone.classList.add("is-dragover");
  });
  dropzone.addEventListener("dragleave", () => dropzone.classList.remove("is-dragover"));
  dropzone.addEventListener("drop", (e) => {
    e.preventDefault();
    dropzone.classList.remove("is-dragover");
    handleFileUpload(e.dataTransfer?.files);
  });
  fileInput.addEventListener("change", () => handleFileUpload(fileInput.files));

  filesList.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-upload-id]");
    if (!btn) return;
    const uid = btn.dataset.uploadId;
    uploadedFiles = uploadedFiles.filter((f) => f.id !== uid);
    renderUploadedFiles();
    fetch(`/api/podcasts/sources/${encodeURIComponent(uid)}`, { method: "DELETE" }).catch(() => { });
  });

  durationGroup.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-duration]");
    if (!btn) return;
    selectedDuration = btn.dataset.duration || "10m";
    for (const el of durationGroup.querySelectorAll(".seg-btn")) {
      const active = el.dataset.duration === selectedDuration;
      el.classList.toggle("is-active", active);
      el.setAttribute("aria-pressed", String(active));
    }
  });

  styleGroup.addEventListener("click", (e) => {
    const card = e.target.closest("[data-style]");
    if (!card) return;
    selectedStyle = card.dataset.style || "simple";
    for (const el of styleGroup.querySelectorAll(".style-card")) {
      const active = el.dataset.style === selectedStyle;
      el.classList.toggle("is-active", active);
      el.setAttribute("aria-pressed", String(active));
    }
  });

  swapHostsBtn.addEventListener("click", () => {
    const prevVoiceA = hostAVoiceSelect.value;
    const prevVoiceB = hostBVoiceSelect.value;
    const prevNameA = hostANameInput.value;

    if (prevVoiceB && Array.from(hostAVoiceSelect.options).some((o) => o.value === prevVoiceB)) {
      hostAVoiceSelect.value = prevVoiceB;
    }
    if (prevVoiceA && Array.from(hostBVoiceSelect.options).some((o) => o.value === prevVoiceA)) {
      hostBVoiceSelect.value = prevVoiceA;
    }

    hostANameInput.value = hostBNameInput.value;
    hostBNameInput.value = prevNameA;
  });

  hostAPreviewBtn.addEventListener("click", () =>
    previewVoice(TTS_PROVIDER, hostAVoiceSelect.value, hostAPreviewBtn)
  );
  hostBPreviewBtn.addEventListener("click", () =>
    previewVoice(TTS_PROVIDER, hostBVoiceSelect.value, hostBPreviewBtn)
  );

  speedRange.addEventListener("input", () => {
    speedValue.textContent = `${Number(speedRange.value).toFixed(2)}×`;
  });

  generateBtn.addEventListener("click", submitPodcast);
  cancelBtn.addEventListener("click", () => sendCommand({ type: "cancel_podcast" }));

  historyList.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-podcast-id]");
    if (!btn) return;
    sendCommand({ type: "get_podcast", podcast_id: btn.dataset.podcastId });
  });

  playBtn.addEventListener("click", async () => {
    if (!audioEl.src) return;
    if (audioEl.paused) {
      try {
        await audioEl.play();
      } catch (err) {
        showError(`Failed to start playback: ${err.message}`);
      }
    } else {
      audioEl.pause();
    }
  });

  rateBtn.addEventListener("click", () => {
    rateIndex = (rateIndex + 1) % PLAYBACK_RATES.length;
    const rate = PLAYBACK_RATES[rateIndex];
    audioEl.playbackRate = rate;
    rateBtn.textContent = `${rate}×`;
  });

  timelineEl.addEventListener("pointerdown", (e) => {
    isScrubbing = true;
    timelineEl.setPointerCapture(e.pointerId);
    seekFromClientX(e.clientX);
  });
  timelineEl.addEventListener("pointermove", (e) => {
    if (isScrubbing) seekFromClientX(e.clientX);
  });
  timelineEl.addEventListener("pointerup", () => {
    isScrubbing = false;
  });
  timelineEl.addEventListener("keydown", (e) => {
    if (!audioEl.duration) return;
    if (e.key === "ArrowRight") {
      audioEl.currentTime = Math.min(audioEl.duration, audioEl.currentTime + 5);
    } else if (e.key === "ArrowLeft") {
      audioEl.currentTime = Math.max(0, audioEl.currentTime - 5);
    }
  });

  audioEl.addEventListener("play", syncPlayButtonIcon);
  audioEl.addEventListener("pause", () => {
    syncPlayButtonIcon();
    if (activeEpisode && activeEpisode.id) {
      sendCommand({
        type: "update_podcast_progress",
        podcast_id: activeEpisode.id,
        position_s: audioEl.currentTime || 0,
      });
    }
  });
  audioEl.addEventListener("ended", () => {
    syncPlayButtonIcon();
    if (activeEpisode && activeEpisode.id) {
      sendCommand({
        type: "update_podcast_progress",
        podcast_id: activeEpisode.id,
        position_s: audioEl.duration || activeEpisode.duration_s || 0,
      });
    }
  });
  audioEl.addEventListener("timeupdate", () => {
    const dur = audioEl.duration || activeEpisode?.duration_s || 0;
    const cur = audioEl.currentTime || 0;
    if (!isScrubbing) {
      updatePlayheadVisual(cur, dur);
    }
    highlightActiveTurn(cur);

    const now = Date.now();
    if (activeEpisode && now - lastSavedProgressAt > 4000) {
      lastSavedProgressAt = now;
      sendCommand({
        type: "update_podcast_progress",
        podcast_id: activeEpisode.id,
        position_s: cur,
      });
    }
  });

  transcriptEl.addEventListener("click", async (e) => {
    const btn = e.target.closest(".transcript-turn");
    if (!btn || !audioEl.src) return;
    const startS = Number(btn.dataset.startS || 0);
    audioEl.currentTime = startS;
    updatePlayheadVisual(startS, audioEl.duration || activeEpisode?.duration_s || 0);
    highlightActiveTurn(startS);
    if (audioEl.paused) {
      try {
        await audioEl.play();
      } catch {
        // Autoplay may be blocked; seek still succeeded.
      }
    }
  });

  openFolderBtn.addEventListener("click", async () => {
    if (!activeEpisode) return;
    try {
      const resp = await fetch(`/api/podcasts/${encodeURIComponent(activeEpisode.id)}/open-folder`, {
        method: "POST",
      });
      if (!resp.ok) {
        const data = await resp.json().catch(() => ({}));
        throw new Error(data.detail || `HTTP ${resp.status}`);
      }
    } catch (err) {
      onShowGlobalError(err.message || "Failed to open episode folder.");
    }
  });

  deleteBtn.addEventListener("click", () => {
    if (!activeEpisode) return;
    if (!window.confirm(`Delete episode "${activeEpisode.title}" and its MP3 file?`)) {
      return;
    }
    sendCommand({ type: "delete_podcast", podcast_id: activeEpisode.id });
  });

  return {
    onTabActivated() {
      loadVoicesCatalog();
      if (state.connected) {
        sendCommand({ type: "list_podcasts" });
      }
    },
    syncControls,
    showError,
    handlePodcastsList() {
      renderHistory();
      syncControls();
      if (!activeEpisode && state.podcasts.length > 0 && state.connected) {
        sendCommand({ type: "get_podcast", podcast_id: state.podcasts[0].id });
      } else if (activeEpisode && !state.podcasts.some((p) => p.id === activeEpisode.id)) {
        renderEpisode(null);
      }
    },
    handlePodcastDetail(episode) {
      renderEpisode(episode);
      syncControls();
    },
    handlePodcastStarted(episode) {
      state.runningPodcastId = episode.id;
      uploadedFiles = [];
      renderUploadedFiles();
      episodeView.hidden = true;
      renderProgressPanel(episode.title, episode.stage || "ingesting", "Starting generation...", 0.04);
      syncControls();
    },
    handlePodcastStage(event) {
      state.runningPodcastId = event.podcast_id;
      const title =
        (state.podcasts.find((p) => p.id === event.podcast_id) || {}).title ||
        progressTitle.textContent ||
        "New Episode";
      renderProgressPanel(title, event.stage, event.detail, event.progress);
      syncControls();
    },
    handlePodcastDone(episode) {
      state.runningPodcastId = null;
      progressPanel.hidden = true;
      renderEpisode(episode);
      syncControls();
    },
    handlePodcastError(event) {
      state.runningPodcastId = null;
      progressPanel.hidden = true;
      showError(event.error || "Podcast generation error.");
      if (event.podcast) {
        renderEpisode(event.podcast);
      }
      syncControls();
    },
    handlePodcastDeleted(podcastId) {
      if (activeEpisode && activeEpisode.id === podcastId) {
        audioEl.pause();
        renderEpisode(null);
      }
    },
  };
}
