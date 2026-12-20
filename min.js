/*
✨ CoonDev • https://dev.coonlink.com/

 ▄█▄    ████▄ ████▄    ▄   ██▄   ▄███▄      ▄
 █▀ ▀▄  █   █ █   █     █  █  █  █▀   ▀      █
 █   ▀  █   █ █   █ ██   █ █   █ ██▄▄   █     █
 █▄  ▄▀ ▀████ ▀████ █ █  █ █  █  █▄   ▄▀ █    █
 ▀███▀              █  █ █ ███▀  ▀███▀    █  █
                    █   ██                 █▐
                                           ▐
*/
    
    const video = document.getElementById('bg-video');
    const CDN = "{{cdn}}"
    const SUMUP_SDK = '{{sumup.sdk}}';
    const V = '?v=' + Date.now();
    const loader = document.getElementById('loader');
    const loadImg = f => new Promise(r => { const i = new Image(); i.src = CDN + f; i.decode ? i.decode().then(r, r) : (i.onload = i.onerror = r); });
    const critical = ['logo.min.webp', 'bg.jpg', 'postcard_man_final.min.webp', 'postcard_elf_girl_final.min.webp', 'envelope.min.webp', 'paper.min.webp'];
    Promise.race([Promise.all([...critical.map(loadImg), document.fonts.load('1rem Shift'), new Promise(r => video.readyState >= 2 ? r() : video.addEventListener('loadeddata', r, {once: true}))]), new Promise(r => setTimeout(r, 10000))]).then(() => {
      loader.classList.add('done');
      setTimeout(() => loader.remove(), 700);
      ['paper-opening.new.webm', 'envelope-open.mp4'].forEach(f => fetch(CDN + f).catch(() => {}));
      fetch(CDN + 'paper-closing.webm' + V).catch(() => {});
    });
    
    let clientIp = '';
    
    (async () => {
      try {
        const options = { cache: 'no-store' };
        if (AbortSignal.timeout) options.signal = AbortSignal.timeout(3000);
        const response = await fetch('https://ipv4-check-perf.radar.cloudflare.com/', options);
        const info = await response.json();
        if (typeof info.ip_address === 'string') clientIp = info.ip_address;
      } catch {}
    })();
    
    function goFullscreen() {
      if (document.fullscreenElement || document.webkitFullscreenElement) return;
      const el = document.documentElement;
      if (el.requestFullscreen) {el.requestFullscreen().catch(() => {});} else if (el.webkitRequestFullscreen) {el.webkitRequestFullscreen();}
    }

    const envelope = document.getElementById('envelope');
    const envelopeVideo = document.getElementById('envelope-video');
    const envelopeCanvas = document.getElementById('envelope-canvas');
    const canvasCtx = envelopeCanvas.getContext('2d', { willReadFrequently: true });
    envelopeCanvas.width = 192;
    envelopeCanvas.height = 256;
    let keying = false;
    let canReadCanvas = true;
    const stage = document.getElementById('letter-stage');
    const paperVideo = document.getElementById('paper-video');
    const paper = document.getElementById('letter-paper');
    const form = document.getElementById('letter-form');
    const toast = document.getElementById('toast');
    const sentVideo = document.getElementById('sent-video');
    let sentResult = null;
    let closingPaper = false;
    let closingFallback = false;
    let fingerprintPromise = null;
    let wishToken = '';
    let wishLocked = false;

    async function computeFingerprint() {
      const parts = [navigator.userAgent, navigator.platform || '', navigator.language || '', (navigator.languages || []).join(','), navigator.hardwareConcurrency || 0, navigator.deviceMemory || 0, navigator.maxTouchPoints || 0, screen.colorDepth, Intl.DateTimeFormat().resolvedOptions().timeZone, new Date().getFullYear()];
      try {
        const gl = document.createElement('canvas').getContext('webgl');
        const ext = gl.getExtension('WEBGL_debug_renderer_info');
        parts.push(gl.getParameter(ext ? ext.UNMASKED_VENDOR_WEBGL : gl.VENDOR));
        parts.push(gl.getParameter(ext ? ext.UNMASKED_RENDERER_WEBGL : gl.RENDERER));
      } catch {}
      try {
        let id = localStorage.getItem('santa_device_id');
        if (!id) { id = crypto.randomUUID ? crypto.randomUUID() : String(Math.random()) + Date.now(); localStorage.setItem('santa_device_id', id); }
        parts.push(id);
      } catch {}
      const data = new TextEncoder().encode(parts.join('|'));
      if (crypto.subtle) {
        const hash = await crypto.subtle.digest('SHA-256', data);
        return [...new Uint8Array(hash)].map(b => b.toString(16).padStart(2, '0')).join('');
      }
      let h1 = 0x811c9dc5, h2 = 0x01000193;
      for (const b of data) { h1 = Math.imul(h1 ^ b, 0x01000193) >>> 0; h2 = Math.imul(h2 + b, 0x85ebca6b) >>> 0; }
      return (h1.toString(16).padStart(8, '0') + h2.toString(16).padStart(8, '0')).repeat(4);
    }

    function deviceFingerprint() {
      if (!fingerprintPromise) fingerprintPromise = computeFingerprint();
      return fingerprintPromise;
    }

    async function ensureToken() {
      if (wishToken) return wishToken;
      try {
        const response = await fetch('/api/token', { credentials: 'same-origin' });
        const result = await response.json();
        wishToken = result.token || '';
      } catch {}
      return wishToken;
    }

    function markWishSent() {
      envelope.classList.add('gone');
      try { localStorage.setItem('wish_spent_year', String(new Date().getFullYear())); } catch {}
    }

    async function checkSpent() {
      await ensureToken();
      const fp = await deviceFingerprint();
      let localSpent = false;
      try { localSpent = localStorage.getItem('wish_spent_year') === String(new Date().getFullYear()); } catch {}
      try {
        const response = await fetch('/api/status?fp=' + encodeURIComponent(fp));
        const result = await response.json();
        if (result.sent) { goToSecondPage(); return; }
        try { localStorage.removeItem('wish_spent_year'); } catch {}
      } catch {
        if (localSpent) goToSecondPage();
      }
    }
    checkSpent();

    function drawKeyedFrame() {
      const w = envelopeCanvas.width, h = envelopeCanvas.height;
      canvasCtx.drawImage(envelopeVideo, 0, 0, w, h);
      if (canReadCanvas) {
        try {
          const frame = canvasCtx.getImageData(0, 0, w, h);
          const d = frame.data;
          for (let i = 0; i < d.length; i += 4) {
            const luma = Math.max(d[i], d[i + 1], d[i + 2]);
            if (luma <= 12) d[i + 3] = 0;
            else if (luma < 36) d[i + 3] = Math.round(255 * (luma - 12) / 24);
          }
          canvasCtx.putImageData(frame, 0, 0);
        } catch {
          canReadCanvas = false;
          envelopeCanvas.style.mixBlendMode = 'lighten';
        }
      }
    }

    function keyFrame() {
      if (!keying) return;
      drawKeyedFrame();
      requestAnimationFrame(keyFrame);
    }

    function openLetter() {
      goFullscreen();
      paper.hidden = true;
      stage.hidden = true;
      envelope.classList.add('opening');
      envelopeCanvas.hidden = false;
      keying = true;
      requestAnimationFrame(keyFrame);
      envelopeVideo.currentTime = 0;
      envelopeVideo.play().catch(() => {});
    }

    function openPaperVideo() {
      envelopeVideo.pause();
      drawKeyedFrame();
      keying = false;
      stage.hidden = false;
      paperVideo.hidden = false;
      paperVideo.classList.remove('fade-out');
      paperVideo.currentTime = 0;
      paperVideo.playbackRate = 1;
      paperVideo.style.mixBlendMode = 'screen';
      paperVideo.play().catch(() => {});
    }

    function showPaper() {
      paperVideo.classList.add('fade-out');
      paper.hidden = false;
      form.querySelector('input[name="name"]').focus();
      setTimeout(() => { paperVideo.pause(); paperVideo.hidden = true; }, 700);
    }

    function closeLetter() {
      paper.hidden = true;
      stage.hidden = true;
      envelopeVideo.pause();
      envelopeVideo.currentTime = 0;
      keying = false;
      envelopeCanvas.hidden = true;
      paperVideo.pause();
      paperVideo.currentTime = 0;
      paperVideo.classList.remove('fade-out');
      envelope.classList.remove('opening');
    }

    function startExperience() {
      video.play().catch(() => {});
      video.classList.add('visible');
      markWishSent();
      toast.classList.add('show');
      setTimeout(() => toast.classList.remove('show'), 6000);
    }

    function meltLetter() {form.classList.add('melting');}

    function playSentVideo(result) {
      sentResult = result;
      closingPaper = true;
      closingFallback = false;
      meltLetter();
      setTimeout(() => {
        paper.hidden = true;
        form.classList.remove('melting');
        sentVideo.pause();
        sentVideo.hidden = true;
        sentVideo.removeAttribute('src');
        paperVideo.pause();
        paperVideo.hidden = false;
        paperVideo.classList.remove('fade-out');
        paperVideo.style.opacity = '1';
        paperVideo.style.mixBlendMode = 'screen';
        paperVideo.innerHTML = '';
        paperVideo.src = CDN + 'paper-closing.webm' + V;
        paperVideo.load();

        const playClosing = () => {
          paperVideo.currentTime = 0;
          paperVideo.playbackRate = 1.15;
          const p = paperVideo.play();
          if (p && p.catch) {
            p.catch(() => {
              if (!closingFallback) {
                closingFallback = true;
                paperVideo.pause();
                paperVideo.src = CDN + 'paper-closing.mp4';
                paperVideo.load();
                paperVideo.playbackRate = 1.15;
                paperVideo.play().catch(() => {
                  closingPaper = false;
                  showSentClip();
                });
              } else {
                closingPaper = false;
                showSentClip();
              }
            });
          }
        };
        playClosing();
      }, 700);
    }

    function showSentClip() {
      closingPaper = false;
      paper.hidden = true;
      paperVideo.pause();
      setTimeout(() => {
        paperVideo.hidden = true;
        paperVideo.style.opacity = '';
        paperVideo.style.mixBlendMode = '';
      }, 700);
      stage.hidden = false;
      sentVideo.pause();
      sentVideo.hidden = false;
      sentVideo.src = CDN + (sentResult === 'fail' ? 'letter-sent-unsuccessful.mp4' : 'letter-sent-successfully.mp4');
      sentVideo.load();
      requestAnimationFrame(() => {
        sentVideo.classList.add('result-visible');
        const p = sentVideo.play();
        if (p && p.catch) p.catch(() => finishSentVideo());
      });
    }

    function finishSentVideo() {
      if (!sentResult) return;
      sentResult = null;
      sentVideo.pause();
      setTimeout(goToSecondPage, 1000);
    }

    function goToSecondPage() {
      markWishSent();
      location.href = '{{services.stream_url}}';
    }

    sentVideo.addEventListener('ended', finishSentVideo);
    sentVideo.addEventListener('error', finishSentVideo);
    envelope.addEventListener('click', () => { if (envelopeCanvas.hidden) openLetter(); });
    envelopeVideo.addEventListener('ended', openPaperVideo);
    envelopeCanvas.addEventListener('click', () => { envelopeVideo.pause(); openPaperVideo(); });
    envelopeVideo.addEventListener('error', () => { if (!envelopeCanvas.hidden) openPaperVideo(); });
    paperVideo.addEventListener('ended', () => {
      if (closingPaper) { closingPaper = false; showSentClip(); }
      else showPaper();
    });
    paperVideo.addEventListener('click', () => {
      if (!closingPaper) {
        paperVideo.pause();
        showPaper();
      }
    });
    paperVideo.addEventListener('error', () => {
      if (closingPaper && !closingFallback && (paperVideo.src || '').includes(CDN + 'paper-closing.webm')) {
        closingFallback = true;
        paperVideo.src = CDN + 'paper-closing.mp4';
        paperVideo.currentTime = 0;
        paperVideo.play().catch(() => { closingPaper = false; showSentClip(); });
        return;
      }
      if (closingPaper) { closingPaper = false; showSentClip(); }
      else if (!stage.hidden) showPaper();
    });
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && (!paper.hidden || !stage.hidden)) closeLetter(); });
    
    function showToast(message, isError = false) {
      toast.textContent = message;
      toast.classList.toggle('error', isError);
      toast.classList.add('show');
      clearTimeout(showToast.timer);
      showToast.timer = setTimeout(() => toast.classList.remove('show'), 6000);
    }

    let paidCheckout = '';
    let paidVoice = false;

    let payMin = 1;
    let payVoicePrice = 0;
    let payWidget = null;
    let payCheckout = '';

    function loadSumupSdk() {
      if (window.SumUpCard) return Promise.resolve();
      if (!window.sumupSdkPromise) {
        window.sumupSdkPromise = new Promise((resolve, reject) => {
          const script = document.createElement('script');
          script.src = SUMUP_SDK;
          script.onload = resolve;
          script.onerror = reject;
          document.head.appendChild(script);
        });
      }
      return window.sumupSdkPromise;
    }

    function waitForPaid(checkoutId, attempts = 8) {
      return fetch('/api/checkout?id=' + encodeURIComponent(checkoutId))
        .then((response) => response.json())
        .then((check) => {
          if (check.status === 'PAID') return true;
          if (attempts <= 1 || (check.status && check.status !== 'PENDING')) return false;
          return new Promise((resolve) => setTimeout(resolve, 2000)).then(() => waitForPaid(checkoutId, attempts - 1));
        })
        .catch(() => false);
    }

    async function openPayment() {
      if (paidCheckout) return;
      const box = document.getElementById('pay-inline');
      if (!box) return;
      box.hidden = false;
      if (payWidget) return;
      const status = document.getElementById('pay-status');
      status.textContent = 'Creating checkout...';
      try {
        await loadSumupSdk();
        const amount = Math.round((payMin + payVoicePrice) * 100) / 100;
        const response = await fetch('/api/checkout', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({amount, description: 'Santa letter with voice'})});
        const result = await response.json().catch(() => ({}));
        if (!result.id) throw new Error(result.message || 'checkout failed');
        payCheckout = result.id;
        status.textContent = '';
        const savePay = () => { try { sessionStorage.setItem('payCheckout', JSON.stringify({id: result.id, name: form.querySelector('input[name="name"]').value, wish: form.querySelector('textarea[name="wish"]').value})); } catch {} };
        savePay();
        payWidget = SumUpCard.mount({
          id: 'sumup-card', checkoutId: result.id, amount: amount.toFixed(2), currency: 'EUR', locale: 'en-GB',
          onResponse(type) {
            if (type === 'auth-screen') savePay();
            if (type !== 'success') {
              if (type === 'fail' || type === 'error') status.textContent = `Payment: ${type}`;
              return;
            }
            status.textContent = 'Checking the payment...';
            waitForPaid(result.id).then((ok) => {
              if (!ok) {
                status.textContent = 'Payment is still processing, try again in a minute.';
                return;
              }
              try { sessionStorage.removeItem('payCheckout'); } catch {}
              paidCheckout = result.id;
              paidVoice = true;
              status.textContent = 'Paid.';
              setTimeout(() => { box.hidden = true; }, 800);
              form.requestSubmit();
            });
          },
        });
      } catch (error) {
        status.textContent = (error && error.message) || 'Payment is unavailable right now.';
      }
    }

    (async () => {
      let saved = null;
      try { saved = JSON.parse(sessionStorage.getItem('payCheckout') || 'null'); } catch {}
      if (!saved || !saved.id || !/[?&]payment=1/.test(location.search)) return;
      history.replaceState(null, '', location.pathname);
      form.querySelector('input[name="name"]').value = saved.name || '';
      form.querySelector('textarea[name="wish"]').value = saved.wish || '';
      if (!(await waitForPaid(saved.id, 15))) return showToast('Payment is still processing, reload in a minute.', true);
      try { sessionStorage.removeItem('payCheckout'); } catch {}
      paidCheckout = saved.id; paidVoice = true; form.requestSubmit();
    })();

    function closePayment() {
      if (payWidget) {
        try { payWidget.unmount(); } catch {}
        payWidget = null;
        payCheckout = '';
      }
      const box = document.getElementById('pay-inline');
      if (box) box.hidden = true;
    }

    let voiceOption = null;
    fetch('/api/load').then((response) => response.json()).then((load) => {
      if (!load) return;
      payMin = Number(load.min_amount) || 1;
      payVoicePrice = Number(load.voice_price) || 0;
      if (!payVoicePrice) return;
      voiceOption = document.createElement('label');
      voiceOption.className = 'voice-option';
      voiceOption.innerHTML = `<input type="checkbox"> Voice it on stream (+€${payVoicePrice.toFixed(2)})`;
      form.querySelector('.letter-actions').before(voiceOption);
      const box = document.createElement('div');
      box.id = 'pay-inline';
      box.hidden = true;
      box.innerHTML = '<div id="sumup-card"></div><p id="pay-status"></p>';
      document.body.appendChild(box);
      box.addEventListener('click', (event) => { if (event.target === box) { voiceOption.querySelector('input').checked = false; closePayment(); } });
      voiceOption.querySelector('input').addEventListener('change', (event) => {
        if (event.target.checked) openPayment();
        else closePayment();
      });
    }).catch(() => {});

    const wishField = form.querySelector('textarea[name="wish"]');
    wishField.addEventListener('scroll', () => {
      wishField.style.backgroundPosition = `0 ${-wishField.scrollTop}px`;
    });

    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      if (wishLocked || !form.reportValidity()) return;
      const submitButton = form.querySelector('button[type="submit"]');
      const nameInput = form.querySelector('input[name="name"]');
      const wishInput = form.querySelector('textarea[name="wish"]');
      const wantsVoice = Boolean(voiceOption && voiceOption.querySelector('input').checked);
      if (!paidCheckout && wantsVoice) {
        openPayment();
        showToast('Complete the payment below first.', true);
        return;
      }
      const captcha = typeof turnstile !== 'undefined' ? (turnstile.getResponse() || '') : '';
      const payload = {name: nameInput.value.trim(),wish: wishInput.value.trim(),fingerprint: await deviceFingerprint(),ip: clientIp,captcha,checkout: paidCheckout,voice: paidVoice};
      const token = await ensureToken();
      submitButton.disabled = true;
      submitButton.textContent = 'Sending...';
      let retry = false;
      try {
        const response = await fetch('/api/letter', {method: 'POST',headers: { 'Content-Type': 'application/json', 'X-Wish-Token': token },body: JSON.stringify(payload)});
        const result = await response.json().catch(() => ({}));
        if (!response.ok || !result.ok) {
          if (result.retry) {
            retry = true;
            if (result.code === 'payment') { paidCheckout = ''; paidVoice = false; }
            showToast(result.message || 'Please try again.', true);
            if (typeof turnstile !== 'undefined') turnstile.reset();
            return;
          }
          playSentVideo(response.status === 409 ? 'ok' : 'fail');
          return;
        }
        form.reset();
        playSentVideo('ok');
      } catch {playSentVideo('fail');} finally {
        if (!retry) wishLocked = true;
        submitButton.disabled = retry ? false : true;
        submitButton.textContent = 'Send a letter';
      }
    });

    video.addEventListener('ended', () => {
      video.currentTime = 0;
      video.play().catch(() => {});
    });

    video.addEventListener('playing', () => {document.getElementById('bg-poster').style.opacity = '0';});
    
    video.addEventListener('error', () => {
      video.style.display = 'none';
      document.body.style.background = 'radial-gradient(circle at 50% 40%, #223, #000)';
    });

    const EDGE_GRID = 64;
    const EDGE_PROFILES = [[[.503, .543], [.503, .543], [.503, .543], [.503, .543], [.503, .541], [.503, .672], [.346, .704], [.331, .714], [.325, .717], [.323, .717], [.323, .934], [.162, .959], [.134, .980], [.115, .983], [.085, .986], [.055, .993],[.044, .998], [.036, .998], [.031, .992], [.030, .978], [.031, .968], [.028, .962], [.026, .959], [.030, .962], [.031, .972], [.022, .977], [.020, .976], [.021, .968], [.031, .956], [.038, .947], [.041, .941], [.040, .941], [.035, .932], [.026, .921], [.024, .916], [.025, .915], [.031, .916], [.039, .910], [.043, .906], [.037, .914], [.029, .921], [.022, .935], [.014, .939], [.005, .932], [.002, .923], [.003, .921], [.007, .910], [.017, .902], [.026, .899], [.033, .894], [.029, .896], [.016, .894], [.006, .880], [.006, .870], [.018, .874], [.007, .874], [.003, .870], [.003, .854], [.000, .853], [.000, .843], [.010, .833], [.028, .821], [.038, .793], [.099, .485]],[[.507, .542], [.506, .542], [.506, .542], [.506, .541], [.506, .541], [.506, .660], [.374, .677], [.356, .687], [.349, .695], [.343, .700], [.340, .700], [.227, .887], [.195, .903], [.150, .944], [.114, .956], [.099, .966], [.095, .971], [.095, .972], [.097, .972], [.088, .971], [.078, .963], [.077, .956], [.077, .951], [.078, .951], [.079, .958], [.082, .960], [.082, .959], [.075, .955], [.063, .962], [.061, .966], [.063, .972], [.066, .974], [.063, .974], [.056, .970], [.047, .961], [.044, .955], [.045, .960], [.050, .962], [.054, .962], [.054, .955], [.049, .955], [.042, .963], [.038, .969], [.029, .974], [.022, .984], [.021, .987], [.022, .985], [.027, .981], [.030, .980],[.026, .990], [.019, .996], [.010, .997], [.005, .997], [.001, .996], [.001, .991], [.004, .987], [.011, .987], [.018, .982], [.015, .974], [.014, .962], [.016, .958], [.030, .955], [.042, .939], [.100, .923]]];
   const pieces = [...document.querySelectorAll('.postcard-half')].map((el, i) => ({el, profile: EDGE_PROFILES[i], ox: 0, oy: 0, vx: 0, vy: 0,drag: false, lastX: 0, lastY: 0, lastT: 0, phase: i * 2.4,base: null, angle: 0, angularVelocity: 0}));

    function measure() {
      pieces.forEach(p => {
        p.el.style.transform = 'none';
        p.ox = p.oy = p.vx = p.vy = p.angle = p.angularVelocity = 0;
      });
      pieces.forEach(p => { p.base = p.el.getBoundingClientRect(); });
    }

    function rectOf(p) {return {left: p.base.left + p.ox, right: p.base.right + p.ox,top: p.base.top + p.oy, bottom: p.base.bottom + p.oy,width: p.base.width, height: p.base.height};}

    function clampPiece(p) {
      const maxX = innerWidth * .35, maxY = innerHeight * .3;
      p.ox = Math.max(-maxX, Math.min(maxX, p.ox));
      p.oy = Math.max(-maxY, Math.min(0, p.oy));
      p.vx = Math.max(-900, Math.min(900, p.vx));
      p.vy = Math.max(-900, Math.min(0, p.vy));
    }

    function edgeAt(p, rect, frac, side) {
      const f = Math.max(0, Math.min(1, frac));
      const row = p.profile[Math.round(f * (EDGE_GRID - 1))];
      return rect.left + row[side === 'left' ? 0 : 1] * rect.width;
    }

    function collide() {
      if (!pieces[0].base || !pieces[1].base) return;
      const [a, b] = pieces;
      const ra = rectOf(a), rb = rectOf(b);
      const top = Math.max(ra.top, rb.top);
      const bottom = Math.min(ra.bottom, rb.bottom);
      if (bottom - top < 1) return;
      const left = (ra.left + ra.right) < (rb.left + rb.right) ? a : b;
      const right = left === a ? b : a;
      const rl = rectOf(left), rr = rectOf(right);
      let penetration = 0;
      for (let i = 0; i < 32; i++) {
        const y = top + (bottom - top) * (i + .5) / 32;
        const gap = edgeAt(left, rl, (y - rl.top) / rl.height, 'right') - edgeAt(right, rr, (y - rr.top) / rr.height, 'left');
        penetration = Math.max(penetration, gap);
      }
      if (penetration <= 0) return;
      const correction = Math.min(penetration * .22, 5);
      if (!left.drag) left.ox -= correction;
      if (!right.drag) right.ox += correction;
      const closingSpeed = right.vx - left.vx;
      if (closingSpeed < 0) {
        const impulse = -(1 + .06) * closingSpeed * .5;
        if (!left.drag) left.vx -= impulse;
        if (!right.drag) right.vx += impulse;
      }
      const sharedY = (left.vy + right.vy) * .5;
      if (!left.drag) left.vy += (sharedY - left.vy) * .12;
      if (!right.drag) right.vy += (sharedY - right.vy) * .12;
    }

    pieces.forEach(p => {
      p.el.addEventListener('pointerdown', e => {
        e.preventDefault();
        p.drag = true;
        p.vx = p.vy = 0;
        try { p.el.setPointerCapture(e.pointerId); } catch {}
        p.el.classList.add('dragging');
        p.lastX = e.clientX; p.lastY = e.clientY; p.lastT = performance.now();
      });
      p.el.addEventListener('pointermove', e => {
        if (!p.drag) return;
        const now = performance.now();
        const dt = Math.max((now - p.lastT) / 1000, 1 / 240);
        const dx = e.clientX - p.lastX, dy = e.clientY - p.lastY;
        p.ox += dx;
        p.oy += dy;
        const measuredVX = dx / dt, measuredVY = dy / dt;
        p.vx = p.vx * .78 + measuredVX * .22;
        p.vy = p.vy * .78 + measuredVY * .22;
        p.angularVelocity = p.angularVelocity * .8 + (dx / Math.max(p.base?.width || 1, 1)) * 1.8;
        p.lastX = e.clientX; p.lastY = e.clientY; p.lastT = now;
        clampPiece(p);
      });
      const end = () => {
        if (!p.drag) return;
        p.drag = false;
        p.vx = Math.max(-420, Math.min(420, p.vx));
        p.vy = Math.max(-300, Math.min(0, p.vy));
        p.el.classList.remove('dragging');
      };
      p.el.addEventListener('pointerup', end);
      p.el.addEventListener('pointercancel', end);
      p.el.addEventListener('dragstart', e => e.preventDefault());
    });

    let prevTime = performance.now();
    function tick(now) {
      const dt = Math.min((now - prevTime) / 1000, 1 / 30);
      prevTime = now;
      const t = now / 1000;

      pieces.forEach(p => {
        if (!p.drag) {
          const windX = Math.sin(t * .55 + p.phase) * 7 + Math.sin(t * .21 + p.phase * 1.7) * 4;
          const windY = Math.cos(t * .42 + p.phase) * 2;
          const spring = 13.5, damping = 7.2;
          p.vx += (-spring * p.ox - damping * p.vx + windX) * dt;
          p.vy += (-spring * p.oy - damping * p.vy + windY) * dt;
          p.ox += p.vx * dt;
          p.oy += p.vy * dt;
          p.angularVelocity += (-18 * p.angle - 7.5 * p.angularVelocity) * dt;
          p.angle += p.angularVelocity * dt;
          const targetAngle = Math.max(-.12, Math.min(.12, p.ox * .0018 + p.vx * .00012));
          p.angle += (targetAngle - p.angle) * Math.min(1, dt * 3);
          clampPiece(p);
        }
      });

      collide();
      pieces.forEach(p => {
        if (!p.base) return;
        const angle = Math.max(-.16, Math.min(.16, p.angle));
        p.el.style.transform = `translate3d(${p.ox.toFixed(2)}px, ${p.oy.toFixed(2)}px, 0) rotate(${angle.toFixed(4)}rad)`;
      });
      requestAnimationFrame(tick);
    }

    addEventListener('pageshow', (event) => {if (event.persisted) checkSpent();});

    addEventListener('resize', measure);
    addEventListener('load', () => {
      measure();
      requestAnimationFrame(tick);
    });
