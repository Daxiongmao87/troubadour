/* Browser recording for the shared composer. The caller owns the draft
   and upload. Only a user gesture can start a microphone stream. */
'use strict';

const RECORDING_PROFILE_KEY = 'tb-recording-profile';

function recordingProfile() {
  try { return localStorage.getItem(RECORDING_PROFILE_KEY) === 'general' ? 'general' : 'voice'; }
  catch (error) { return 'voice'; }
}

function recordingSettingsGroup() {
  const group = el('div', 'settings-group');
  group.append(el('h2', null, 'Recording'),
    groupLede('Microphone preference for this browser. Tapping the mic starts recording immediately.'));
  const field = el('div', 'field');
  const label = el('label', null, 'Recording profile');
  label.htmlFor = 'recording-profile';
  const select = el('select');
  select.id = label.htmlFor;
  select.append(new Option('Voice (default)', 'voice'), new Option('General audio', 'general'));
  select.value = recordingProfile();
  select.onchange = () => {
    try { localStorage.setItem(RECORDING_PROFILE_KEY, select.value); }
    catch (error) {
      select.value = recordingProfile();
      toast('Could not save recording preference.', { error: true });
    }
  };
  field.append(label, select);
  group.appendChild(field);
  return group;
}

function recordingPanel(mic, panel, changed) {
  let profile = 'voice';
  const status = el('span', 'recording__status');
  status.setAttribute('role', 'status');
  const action = (label, fn) => {
    const b = el('button', 'btn btn--sm', label);
    b.onclick = fn;
    return b;
  };
  const clock = el('time');
  const wave = el('canvas');
  wave.height = 44;
  wave.setAttribute('aria-label', 'Live microphone waveform');
  let current, file, url, player, observer, animation;
  function release(session) {
    cancelAnimationFrame(animation);
    if (session.stream) session.stream.getTracks().forEach(t => t.stop());
    if (session.context) session.context.close().catch(() => {});
  }
  function discard() {
    if (current) {
      const session = current;
      current = null;
      if (session.recorder && session.recorder.state !== 'inactive') session.recorder.stop();
      release(session);
    }
    if (player) player.pause();
    if (url) URL.revokeObjectURL(url);
    player = url = file = null;
    panel.replaceChildren();
    panel.hidden = true;
    mic.disabled = false;
    window.removeEventListener('pagehide', discard);
    if (observer) observer.disconnect();
    changed();
  }
  function show(...items) {
    panel.hidden = false;
    mic.disabled = true;
    panel.replaceChildren(...items);
    changed();
  }
  function meter(session) {
    const ctx = session.context;
    const analyser = ctx.createAnalyser();
    ctx.createMediaStreamSource(session.stream).connect(analyser);
    const pcm = new Uint8Array(analyser.fftSize);
    const brush = wave.getContext('2d');
    const start = performance.now();
    function draw() {
      if (current !== session) return;
      const seconds = Math.floor((performance.now() - start) / 1000);
      clock.textContent = Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0');
      analyser.getByteTimeDomainData(pcm);
      brush.clearRect(0, 0, wave.width, wave.height);
      brush.strokeStyle = getComputedStyle(panel).color;
      brush.beginPath();
      pcm.forEach((sample, i) => brush.lineTo(i * wave.width / pcm.length, sample * wave.height / 256));
      brush.stroke();
      animation = requestAnimationFrame(draw);
    }
    draw();
  }
  function review(session, chunks) {
    if (current !== session) return;
    release(session);
    current = null;
    if (!chunks.length) {
      status.textContent = 'No audio captured. Try again.';
      retryRecording();
      return;
    }
    const type = chunks[0].type || session.recorder.mimeType;
    const ext = type.split(';')[0].split('/')[1];
    file = new File(chunks, 'recording-' + Date.now() + '.' + ext, { type });
    url = URL.createObjectURL(file);
    player = el('audio');
    player.controls = true;
    player.src = url;
    player.setAttribute('aria-label', 'Review recording');
    status.textContent = 'On this device until Send';
    show(player, clock, status, action('Re-record', () => {
      discard();
      mic.click();
    }), action('Delete recording', discard));
    player.focus();
  }
  async function start() {
    const general = profile === 'general';
    const session = {};
    current = session;
    status.textContent = 'Waiting for microphone…';
    show(status, action('Cancel', discard));
    try {
      const mimeType = ['audio/webm;codecs=opus', 'audio/ogg;codecs=opus', 'audio/mp4']
        .find(type => MediaRecorder.isTypeSupported(type));
      if (!mimeType) throw new Error('No supported audio recorder. Attach an audio file instead.');
      session.context = new AudioContext();
      await session.context.resume();
      if (current !== session) return;
      const stream = await navigator.mediaDevices.getUserMedia({ audio: {
        channelCount: { ideal: general ? 2 : 1 }, sampleRate: { ideal: general ? 48000 : 24000 },
        noiseSuppression: !general, autoGainControl: !general, echoCancellation: !general
      } });
      if (current !== session || !panel.isConnected) {
        stream.getTracks().forEach(t => t.stop());
        return;
      }
      session.stream = stream;
      const recorder = new MediaRecorder(stream, { mimeType, audioBitsPerSecond: general ? 96000 : 32000 });
      session.recorder = recorder;
      const chunks = [];
      recorder.ondataavailable = e => { if (e.data.size) chunks.push(e.data); };
      recorder.onstop = () => review(session, chunks);
      recorder.onerror = () => {
        if (current !== session) return;
        current = null;
        recorder.onstop = recorder.ondataavailable = null;
        if (recorder.state !== 'inactive') recorder.stop();
        release(session);
        status.textContent = 'Recording interrupted. Start again or cancel.';
        retryRecording();
      };
      recorder.start();
      status.textContent = 'Recording';
      const stop = action('Stop recording', () => {
        stop.disabled = true;
        if (recorder.state !== 'inactive') recorder.stop();
        stream.getTracks().forEach(t => t.stop());
      });
      show(wave, clock, status, stop, action('Cancel', discard));
      meter(session);
      stop.focus();
    } catch (error) {
      if (current !== session) return;
      if (error.name === 'NotAllowedError') {
        current = null;
        release(session);
        permissionDenied();
        return;
      }
      if (error.name === 'NotReadableError' || error.name === 'AbortError') {
        // Permission was granted (or already held) but the audio source
        // could not be opened: the mic is busy, another app holds it, or
        // the WebView could not route audio. Keeping the panel open with
        // a retry is the same recovery shape as a denial, without
        // discarding the draft. (On Android, a missing
        // MODIFY_AUDIO_SETTINGS surfaces here as NotReadableError.)
        current = null;
        release(session);
        audioUnavailable();
        return;
      }
      discard();
      toast(error.message || 'Could not start recording.', { error: true });
    }
  }
  function permissionDenied() {
    const android = typeof inAndroidApp === 'function' && inAndroidApp();
    status.textContent = 'Microphone access denied. ' + (android
      ? 'Allow the microphone when Android asks, or open Android Settings → Apps → Troubadour → Permissions → Microphone. Return here and retry.'
      : 'Allow microphone access in your browser’s site permissions, then retry.');
    const retry = action('Retry microphone', start);
    show(profileLabel(), status, retry, action('Cancel', discard));
    retry.focus();
  }
  function audioUnavailable() {
    status.textContent = 'The microphone could not be opened. It may be in use by another app, or audio routing failed. Close anything else using the microphone and try again.';
    const retry = action('Retry microphone', start);
    show(profileLabel(), status, retry, action('Cancel', discard));
    retry.focus();
  }
  function profileLabel() {
    return el('span', 'recording__status', profile === 'general' ? 'General audio' : 'Voice');
  }
  function retryRecording() {
    const retry = action('Retry recording', start);
    show(profileLabel(), status, retry, action('Cancel', discard));
    retry.focus();
  }
  mic.onclick = () => {
    if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder || !window.AudioContext) {
      toast('Recording needs a secure browser with microphone support. Attach an audio file instead.',
        { error: true });
      return;
    }
    window.addEventListener('pagehide', discard);
    observer = new MutationObserver(() => { if (!panel.isConnected) discard(); });
    observer.observe(document.body, { childList: true, subtree: true });
    profile = recordingProfile();
    start();
  };
  return { get file() { return file; }, get busy() { return !!current; }, discard };
}
