/* «Инвентаризация»: живой поиск по номеру и сканер QR-меток (ADR-0042).
 *
 * 1) Живой поиск на странице регистрации: одно поле и запрос к
 *    /inventory/register/search по мере ввода (пауза 220 мс); результаты
 *    перерисовываются без перезагрузки.
 * 2) Сканер на формах привязки метки: кнопка data-inv-scan-start открывает
 *    камеру, найденный код показывается в окне подтверждения и попадает в
 *    поле формы только после нажатия «Подтвердить». Камера: BarcodeDetector
 *    (Chrome/Android), иначе локальный jsQR (iPad/iPhone); при отказе камеры
 *    код с наклейки вводится вручную.
 *
 * Работает только на своих страницах и молча выходит на остальных.
 */
(function () {
  'use strict';

  var SEARCH_DELAY = 220;

  /* ── живой поиск на странице регистрации ─────────────────────────── */

  function initSearch(root) {
    var input = root.querySelector('input[name="q"]');
    var resultsEl = document.getElementById('inv-register-results');
    var countEl = document.getElementById('inv-register-count');
    var createLink = document.getElementById('inv-register-create');
    if (!input || !resultsEl) return;
    var locationId = root.getAttribute('data-location') || '';
    var timer = null;
    var seq = 0;

    function createHref(value) {
      var base = '/inventory/register/new?location=' + encodeURIComponent(locationId);
      var q = String(value || '').trim();
      return q ? base + '&inv=' + encodeURIComponent(q) : base;
    }

    function updateCreate(value) {
      if (createLink) createLink.setAttribute('href', createHref(value));
    }

    function rowHtml(row) {
      var title = '<strong>' + dc.esc(row.name) + '</strong>';
      if (row.inv_number) {
        title += ' <span class="inv-row-inv">№ ' + dc.esc(row.inv_number) + '</span>';
      }
      var sub = dc.esc(row.category || '—');
      if (row.serial_number) sub += ' · зав. ' + dc.esc(row.serial_number);
      sub += ' · ' + dc.esc(row.location || '—');
      var meta = row.has_label
        ? '<span class="inv-status inv-status-in_use">метка ' + dc.esc(row.label_token) + '</span>'
        : '<span class="inv-nolabel">без метки</span>';
      var action = row.has_label
        ? '<a class="btn" href="' + dc.esc(row.card_url) + '">Уже зарегистрирован</a>'
        : '<a class="btn primary" href="' + dc.esc(row.bind_url) + '">Привязать метку</a>';
      return '<li class="inv-row inv-row-plain">' +
        '<div class="inv-row-body">' +
        '<span class="inv-row-title">' + title + '</span>' +
        '<span class="inv-row-sub">' + sub + '</span>' +
        '<span class="inv-row-meta">' + meta + '</span>' +
        '</div>' +
        '<div class="inv-row-actions">' + action + '</div>' +
        '</li>';
    }

    function render(data) {
      var rows = data.results || [];
      var html = '';
      var i;
      for (i = 0; i < rows.length; i++) html += rowHtml(rows[i]);
      if (!rows.length) html = '<li class="empty">Ничего не найдено.</li>';
      resultsEl.innerHTML = html;
      if (countEl) countEl.textContent = 'Найдено: ' + rows.length;
    }

    function clearResults() {
      resultsEl.innerHTML = '';
      if (countEl) countEl.textContent = '';
    }

    function fetchResults(value) {
      var mine = ++seq;
      var url = '/inventory/register/search?location=' +
        encodeURIComponent(locationId) + '&q=' + encodeURIComponent(value);
      dc.apiFetch(url).then(function (data) {
        if (!data || mine !== seq) return;
        render(data);
      }).catch(function (err) {
        if (mine !== seq) return;
        var message = err && err.message ? err.message : 'Не удалось выполнить поиск';
        resultsEl.innerHTML = '<li class="empty">' + dc.esc(message) + '</li>';
        if (countEl) countEl.textContent = '';
      });
    }

    input.addEventListener('input', function () {
      var value = input.value.trim();
      updateCreate(input.value);
      if (timer) {
        clearTimeout(timer);
        timer = null;
      }
      if (!value) {
        seq++;
        clearResults();
        return;
      }
      timer = setTimeout(function () {
        timer = null;
        fetchResults(input.value.trim());
      }, SEARCH_DELAY);
    });

    root.addEventListener('submit', function (event) {
      event.preventDefault();
      if (timer) {
        clearTimeout(timer);
        timer = null;
      }
      var value = input.value.trim();
      if (!value) {
        seq++;
        clearResults();
        return;
      }
      fetchResults(value);
    });
  }

  /* ── сканер QR-меток ──────────────────────────────────────────────── */

  function initScan(form) {
    var overlay = document.getElementById('inv-scan-overlay');
    if (!overlay) return;
    var root = document.getElementById('inv-register-page');
    var video = document.getElementById('inv-scan-video');
    var stage = document.getElementById('inv-scan-stage');
    var confirmStage = document.getElementById('inv-scan-confirm-stage');
    var statusEl = document.getElementById('inv-scan-status');
    var tokenEl = document.getElementById('inv-scan-token');
    var targetEl = document.getElementById('inv-scan-target');
    var retryBtn = document.getElementById('inv-scan-retry');
    var closeBtn = document.getElementById('inv-scan-close');
    var manualInput = document.getElementById('inv-manual-token');
    var manualBtn = document.getElementById('inv-manual-ok');
    var tokenInput = form.querySelector('input[name="token"]');
    var stream = null;
    var timer = null;
    var detector = null;
    var scanning = false;

    function setStatus(text) {
      if (statusEl) statusEl.textContent = text;
    }

    function extractToken(text) {
      var value = String(text || '').trim();
      var match = value.match(/\/i\/([A-Za-z0-9]{4,32})\/?$/);
      if (match) return match[1].toUpperCase();
      var compact = value.replace(/\s+/g, '').toUpperCase();
      return /^[A-Z0-9]{4,32}$/.test(compact) ? compact : '';
    }

    function stopCamera() {
      scanning = false;
      if (timer) {
        clearTimeout(timer);
        timer = null;
      }
      if (stream) {
        stream.getTracks().forEach(function (track) { track.stop(); });
        stream = null;
      }
      if (video) {
        video.pause();
        video.srcObject = null;
      }
    }

    function closeOverlay() {
      stopCamera();
      if (tokenInput) tokenInput.value = '';
      overlay.hidden = true;
    }

    function showStage() {
      if (stage) stage.hidden = false;
      if (confirmStage) confirmStage.hidden = true;
    }

    function showConfirm(token) {
      stopCamera();
      if (tokenInput) tokenInput.value = token;
      if (tokenEl) tokenEl.textContent = token;
      var name = '';
      if (root && root.getAttribute('data-inv-target')) {
        name = root.getAttribute('data-inv-target');
      } else {
        var nameInput = form.querySelector('input[name="name"]');
        if (nameInput && nameInput.value.trim()) name = nameInput.value.trim();
      }
      if (targetEl) {
        targetEl.textContent = name;
        targetEl.hidden = !name;
      }
      if (stage) stage.hidden = true;
      if (confirmStage) confirmStage.hidden = false;
    }

    function handleFound(text) {
      var token = extractToken(text);
      if (!token) {
        setStatus('Это не код метки — наведите камеру на QR ещё раз');
        if (scanning) scanFrame();
        return;
      }
      showConfirm(token);
    }

    function scanFrame() {
      if (!scanning || !video) return;
      if (detector) {
        detector.detect(video).then(function (codes) {
          if (!scanning) return;
          if (codes && codes.length && codes[0].rawValue) {
            handleFound(codes[0].rawValue);
            return;
          }
          timer = setTimeout(scanFrame, 180);
        }).catch(function () {
          detector = null;
          timer = setTimeout(scanFrame, 60);
        });
        return;
      }
      if (window.jsQR && video.readyState >= 2 && video.videoWidth) {
        var width = Math.min(video.videoWidth, 800);
        var height = Math.round(video.videoHeight * width / video.videoWidth);
        var canvas = document.createElement('canvas');
        canvas.width = width;
        canvas.height = height;
        var ctx = canvas.getContext('2d', { willReadFrequently: true });
        if (ctx) {
          ctx.drawImage(video, 0, 0, width, height);
          var image = ctx.getImageData(0, 0, width, height);
          var found = window.jsQR(image.data, width, height, {
            inversionAttempts: 'dontInvert'
          });
          if (found && found.data) {
            handleFound(found.data);
            return;
          }
        }
      }
      timer = setTimeout(scanFrame, 160);
    }

    function startCamera() {
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        setStatus('Камера недоступна — введите код с наклейки вручную');
        if (manualInput) manualInput.focus();
        return;
      }
      navigator.mediaDevices.getUserMedia({
        video: { facingMode: { ideal: 'environment' } },
        audio: false
      }).then(function (media) {
        stream = media;
        if (!video) throw new Error('no video element');
        video.srcObject = media;
        video.setAttribute('playsinline', '');
        return video.play();
      }).then(function () {
        scanning = true;
        if (window.BarcodeDetector) {
          try {
            detector = new window.BarcodeDetector({ formats: ['qr_code'] });
          } catch (error) {
            detector = null;
          }
        }
        scanFrame();
      }).catch(function () {
        setStatus('Не удалось включить камеру — введите код с наклейки вручную');
        if (manualInput) manualInput.focus();
      });
    }

    function beginScan() {
      showStage();
      overlay.hidden = false;
      setStatus('Наведите камеру на QR-метку');
      startCamera();
    }

    function submitManual() {
      if (!manualInput) return;
      var token = extractToken(manualInput.value);
      if (!token) {
        setStatus('Это не код метки — проверьте код на наклейке');
        manualInput.focus();
        return;
      }
      showConfirm(token);
    }

    function handleStartClick() {
      if (form.reportValidity && !form.reportValidity()) return;
      beginScan();
    }

    var buttons = root ? root.querySelectorAll('[data-inv-scan-start]') : [];
    Array.prototype.forEach.call(buttons, function (btn) {
      btn.addEventListener('click', handleStartClick);
    });
    if (manualBtn) manualBtn.addEventListener('click', submitManual);
    if (manualInput) {
      manualInput.addEventListener('keydown', function (event) {
        if (event.key === 'Enter') {
          event.preventDefault();
          submitManual();
        }
      });
    }
    if (retryBtn) retryBtn.addEventListener('click', beginScan);
    if (closeBtn) closeBtn.addEventListener('click', closeOverlay);
  }

  /* ── запуск на своей странице ─────────────────────────────────────── */

  var searchRoot = document.getElementById('inv-register-search');
  if (searchRoot) initSearch(searchRoot);
  var bindForm = document.getElementById('inv-bind-form');
  if (bindForm) initScan(bindForm);
  var newForm = document.getElementById('inv-new-form');
  if (newForm) initScan(newForm);
})();
