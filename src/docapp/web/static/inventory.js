/* Сканер QR-меток для страниц регистрации оборудования (ADR-0042).
 *
 * Работает только на страницах с элементом #inv-register-page и молча выходит
 * на остальных. Камера: BarcodeDetector, где он есть (Chrome/Android), иначе
 * локальный jsQR (iPad/iPhone); при отказе камеры — подсказка ввести код с
 * наклейки вручную. Найденный код подставляется в поле input[name="token"],
 * отправку формы оператор подтверждает кнопкой.
 */
(function () {
  'use strict';

  var root = document.getElementById('inv-register-page');
  if (!root) return;

  var overlay = document.getElementById('inv-scan-overlay');
  var video = document.getElementById('inv-scan-video');
  var statusEl = document.getElementById('inv-scan-status');
  var closeBtn = document.getElementById('inv-scan-close');
  var resultEl = document.getElementById('inv-scan-result');
  var stream = null;
  var timer = null;
  var detector = null;
  var scanning = false;

  function tokenInput() {
    return root.querySelector('input[name="token"]');
  }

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
    if (overlay) overlay.hidden = true;
  }

  function finish(text) {
    var token = extractToken(text);
    if (!token) {
      setStatus('Это не код метки — наведите камеру на QR ещё раз');
      scanFrame();
      return;
    }
    var input = tokenInput();
    if (input) {
      input.value = token;
      input.dispatchEvent(new Event('input', { bubbles: true }));
    }
    stopCamera();
    if (resultEl) resultEl.textContent = 'Код прочитан: ' + token;
  }

  function scanFrame() {
    if (!scanning || !video) return;
    if (detector) {
      detector.detect(video).then(function (codes) {
        if (!scanning) return;
        if (codes && codes.length && codes[0].rawValue) {
          finish(codes[0].rawValue);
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
          finish(found.data);
          return;
        }
      }
    }
    timer = setTimeout(scanFrame, 160);
  }

  function startCamera() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      if (resultEl) resultEl.textContent = 'Камера недоступна — введите код с наклейки вручную';
      return;
    }
    if (overlay) overlay.hidden = false;
    setStatus('Наведите камеру на QR-метку');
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
    });
  }

  Array.prototype.forEach.call(root.querySelectorAll('[data-inv-scan]'), function (btn) {
    btn.addEventListener('click', function () {
      if (scanning) {
        stopCamera();
        return;
      }
      startCamera();
    });
  });
  if (closeBtn) closeBtn.addEventListener('click', stopCamera);
})();
