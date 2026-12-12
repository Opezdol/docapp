/* Потребности (needs.html, analytics.html): форма сестры, доска старшей,
   отчёты. Vanilla JS, без библиотек и CDN (F10); аналитика — в отдельном
   файле needs-analytics.js, общее — в /static/lib/core.js (объект dc).

   Форма заявки — ОДНА на точку (ADR-0037): одно окно поиска по всему каталогу
   и один список, где позиция помечена своей группой. Раздел (растворы или
   медикаменты) выводится из группы препарата и в форме больше не выбирается.
   Движок прежний: под капотом по-прежнему две заявки — своя у каждого раздела,
   со своей отправкой, закрытием недели и отчётом (ТЗ-растворы-медикаменты),
   поэтому сохранение раскладывает строки по разделам само.

   Доска старшей осталась двухсекционной: там разделы нужны, потому что у них
   разные отчёты и своё закрытие недели.

   Роли: форма — nurse/head_nurse/head, доска/отчёты — head_nurse/head
   (ограничение на уровне шаблона и API). */
(function () {
  'use strict';

  /* ── утилиты ────────────────────────────────────────────────────── */

  // Экранирование текста для вставки в HTML.
  var esc = dc.esc;
  var apiFetch = dc.apiFetch;
  var iso = dc.iso;
  var mondayOfWeek = dc.mondayOf;

  function parseQty(s) {
    var n = parseInt(s, 10);
    return isNaN(n) || n < 0 ? 0 : n;
  }

  /* ── разделы (ТЗ-растворы-медикаменты) ──────────────────────────── */

  // Граница раздела выводится из каталога: группа «Растворы» — раздел
  // «растворы», все остальные группы — раздел «медикаменты».
  var SOLUTIONS_GROUP = 'Растворы';
  var CATEGORIES = [
    { key: 'solutions', label: 'Растворы' },
    { key: 'medicaments', label: 'Медикаменты' },
  ];
  var CATEGORY_LABELS = { solutions: 'Растворы', medicaments: 'Медикаменты' };

  // Раздел строки — по группе препарата из каталога.
  function categoryOf(group) {
    return group === SOLUTIONS_GROUP ? 'solutions' : 'medicaments';
  }

  /* ── страница /needs ────────────────────────────────────────────── */

  var app = document.getElementById('needs-app');
  // Аналитика — отдельный сценарий (needs-analytics.js): здесь только
  // форма заявки и доска.
  if (!app) return;

  var ROLE = app.getAttribute('data-role') || '';
  var MY_ID = parseInt(app.getAttribute('data-user-id') || '0', 10);
  var IS_FULL = ROLE === 'head_nurse' || ROLE === 'head';

  var bannerEl = document.getElementById('needs-banner');
  var pointsEl = document.getElementById('needs-points');
  var currentPointEl = document.getElementById('needs-point-name');
  var currentBaseEl = document.getElementById('needs-point-base');
  var pointBarEl = document.getElementById('needs-point-bar');
  var boardEl = document.getElementById('needs-board');
  var boardSolutionsEl = document.getElementById('needs-board-solutions');
  var boardMedicamentsEl = document.getElementById('needs-board-medicaments');
  var boardTabEls = {};
  if (boardEl) {
    var boardTabNodes = boardEl.querySelectorAll('.needs-board-tabs .needs-tab');
    for (var bi = 0; bi < boardTabNodes.length; bi++) {
      var bt = boardTabNodes[bi];
      boardTabEls[bt.getAttribute('data-board-tab')] = bt;
    }
  }
  var formCardEl = document.getElementById('needs-form-card');
  var formEl = document.getElementById('needs-form');

  // Состояние страницы.
  var catalog = { bases: {}, groups: {}, allItems: [] }; // каталог из API
  var currentBase = '';    // база выбранной точки
  var currentPoint = '';   // выбранная точка пополнения
  var week = iso(mondayOfWeek(new Date())); // текущая неделя (пн)
  // Закрытие недель — по базе и разделу: closed[base][category] = true.
  var closed = {};
  // Статусы точек для цветовой индикации сетки: 'base|point' -> статус.
  var pointStatusByKey = {};
  // Метаданные точки: статусы разделов, авторы, право правки, признак
  // «открыта для дополнения» (ADR-0038).
  var pointMeta = {};

  // Единственная форма заявки: строки обеих разделов в одном списке и
  // загруженные заявки разделов в requests[category].
  var formSec = null;
  if (formEl) {
    var formRoot = formEl.querySelector('.needs-section');
    if (formRoot) {
      formSec = {
        root: formRoot,
        search: formRoot.querySelector('.needs-search'),
        results: formRoot.querySelector('.needs-search-results'),
        linesTbody: formRoot.querySelector('.needs-lines'),
        status: formRoot.querySelector('.needs-request-status'),
        saveBtn: formRoot.querySelector('.needs-save'),
        submitBtn: formRoot.querySelector('.needs-submit'),
        lines: [],      // {item, unit, group, category, qty}
        requests: {},   // category -> заявка раздела | null
      };
    }
  }
  updateFormCardState(); // исходно точка не выбрана — форма приглушена

  // Баннер: сообщение + вид (ok/warn/error); прячем по таймеру.
  function showBanner(msg, kind) { dc.banner(bannerEl, msg, kind); }

  /* ── каталог и выбор точки ───────────────────────────────────────── */

  function loadCatalog() {
    return apiFetch('/needs/api/catalog').then(function (data) {
      if (!data) return;
      catalog.bases = data.bases || {};
      catalog.groups = data.groups || {};
      catalog.allItems = [];
      Object.keys(catalog.groups).forEach(function (group) {
        Object.keys(catalog.groups[group]).forEach(function (name) {
          catalog.allItems.push({
            name: name,
            unit: catalog.groups[group][name],
            group: group,
          });
        });
      });
      renderPointGrid();
    }).catch(function (err) {
      showBanner('Не удалось загрузить каталог: ' + err.message, 'error');
    });
  }

  // Закрытые разделы недели (для медсестры: видеть закрытие без доски).
  function loadClosures() {
    return apiFetch('/needs/api/closed?week=' + encodeURIComponent(week)).then(function (data) {
      if (!data) return;
      (data.closed || []).forEach(function (c) {
        (closed[c.base] = closed[c.base] || {})[c.category] = true;
      });
      renderPointGrid(); // обновить бейджи закрытия на сетке точек
    }).catch(function () {
      // тихо: если не вышло — доска (у старшей) или 409 при сохранении подхватят
    });
  }

  // Статусы точек по обоим разделам сразу: в форме разделов нет, поэтому
  // точка помечается «черновик», если хоть один раздел не отправлен — сестре
  // важно то, что осталось доделать.
  function loadPointStatus() {
    pointStatusByKey = {};
    pointMeta = {};
    var jobs = CATEGORIES.map(function (cat) {
      return apiFetch('/needs/api/points?category=' + encodeURIComponent(cat.key) +
        '&week=' + encodeURIComponent(week)).then(function (data) {
        if (!data) return;
        (data.points || []).forEach(function (p) {
          var key = p.base + '|' + p.point;
          var meta = pointMeta[key] || (pointMeta[key] = {
            statuses: {}, authors: {}, canEdit: {}, opened: false, openedByName: '',
          });
          meta.statuses[cat.key] = p.status;
          meta.authors[cat.key] = p.author_name || '';
          meta.canEdit[cat.key] = p.can_edit !== false;
          if (p.opened) {
            meta.opened = true;
            meta.openedByName = p.opened_by_name || '';
          }
          pointStatusByKey[key] = mergeStatus(pointStatusByKey[key] || 'none', p.status);
        });
      }).catch(function () {
        // тихо: без индикации можно работать
      });
    });
    return Promise.all(jobs).then(function () { renderPointGrid(); });
  }

  // Точка занята: в ней есть черновик, который этому пользователю править
  // нельзя (чужая сестра), и старшая точку не открывала (ADR-0038).
  function pointBusy(key) {
    var meta = pointMeta[key];
    if (!meta || meta.opened) return false;
    return CATEGORIES.some(function (cat) {
      return meta.statuses[cat.key] === 'draft' && meta.canEdit[cat.key] === false;
    });
  }

  // Кто ведёт точку — фамилия автора чужого черновика.
  function pointAuthorName(key) {
    var meta = pointMeta[key];
    if (!meta) return '';
    for (var i = 0; i < CATEGORIES.length; i++) {
      var cat = CATEGORIES[i];
      if (meta.statuses[cat.key] === 'draft' && meta.authors[cat.key]) {
        return meta.authors[cat.key];
      }
    }
    return '';
  }

  // Итоговый цвет точки: «черновик» сильнее «отправлено» (осталось доделать).
  function mergeStatus(a, b) {
    if (a === 'draft' || b === 'draft') return 'draft';
    if (a === 'sent' || b === 'sent') return 'sent';
    return 'none';
  }

  // Сетка точек для медсестры: карточки по базам.
  function renderPointGrid() {
    if (!pointsEl) return;
    var baseNames = Object.keys(catalog.bases);
    if (!baseNames.length) {
      pointsEl.innerHTML = '<p class="empty">Каталог пуст.</p>';
      return;
    }
    var html = '';
    baseNames.forEach(function (base) {
      var points = catalog.bases[base] || [];
      if (!points.length) return;
      var badges = CATEGORIES.filter(function (cat) {
        return closed[base] && closed[base][cat.key];
      }).map(function (cat) {
        return '<span class="needs-closed-badge">' + esc(cat.label) + ' закрыт</span>';
      }).join('');
      html += '<div class="needs-base">';
      html += '<h3>' + esc(base) + badges + '</h3>';
      html += '<div class="needs-board-grid">';
      points.forEach(function (point) {
        // Точки с одинаковым названием бывают в обеих базах — сравниваем пару.
        var active = (point === currentPoint && base === currentBase) ? ' needs-point-active' : '';
        var key = base + '|' + point;
        var status = pointStatusByKey[key] || 'none';
        var busy = pointBusy(key);
        var meta = pointMeta[key] || {};
        var extra = busy ? ' needs-point-busy' : (meta.opened ? ' needs-point-open' : '');
        var note = '';
        if (busy) {
          var who = pointAuthorName(key);
          note = '<span class="needs-cell-note">занята' + (who ? ': ' + esc(who) : '') + '</span>';
        } else if (meta.opened) {
          note = '<span class="needs-cell-note">открыта для дополнения</span>';
        }
        html += '<button type="button" class="needs-point-cell' + active + extra + '" ' +
          'data-base="' + esc(base) + '" data-point="' + esc(point) + '">' +
          '<span class="needs-dot ' + esc(status) + '"></span>' +
          '<span class="needs-cell-point">' + esc(point) + '</span>' +
          note +
          '</button>';
      });
      html += '</div></div>';
    });
    pointsEl.innerHTML = html;
  }

  // Показать форму заявки (для полных ролей она скрыта до клика по точке доски).
  function showFormCard() {
    if (formCardEl) formCardEl.classList.remove('needs-form-hidden');
  }

  // Приглушить форму, пока точка не выбрана.
  function updateFormCardState() {
    if (formCardEl) formCardEl.classList.toggle('needs-form-inactive', !currentPoint);
  }

  // Выбрать точку: обновить состояние, заголовок и подсветку, очистить поиск
  // и загрузить заявки обоих разделов.
  function selectPoint(base, point) {
    currentBase = base;
    currentPoint = point;
    showFormCard();
    updateFormCardState();
    // Закреплённая строка над формой: видно, в какую точку пишем, даже когда
    // сетка точек прокручена вверх.
    if (currentPointEl) currentPointEl.textContent = point || '';
    if (currentBaseEl) currentBaseEl.textContent = base ? ('база ' + base) : '';
    if (pointBarEl) pointBarEl.hidden = !point;
    if (pointsEl) {
      pointsEl.classList.toggle('needs-points-selected', !!point);
      renderPointGrid();
    }
    // На доске старшей точку тоже помечаем — она там и выбирается.
    if (boardEl) {
      var boardCells = boardEl.querySelectorAll('.needs-board-cell');
      for (var ci = 0; ci < boardCells.length; ci++) {
        var isOn = boardCells[ci].getAttribute('data-point') === point &&
          boardCells[ci].getAttribute('data-base') === base;
        boardCells[ci].classList.toggle('needs-board-active', isOn);
      }
    }
    if (formSec) {
      formSec.search.value = '';
      formSec.results.hidden = true;
      formSec.results.innerHTML = '';
      formSec.lines = [];
      formSec.requests = {};
      renderLines();
      syncControls();
    }
    loadForm();
    scrollToForm();
  }

  // Прокрутить к форме после выбора точки: на телефоне сетка занимает экран
  // целиком, и без этого кажется, что нажатие ничего не сделало.
  function scrollToForm() {
    if (!formCardEl || typeof formCardEl.scrollIntoView !== 'function') return;
    formCardEl.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  /* ── состояние разделов внутри формы ────────────────────────────── */

  // Что можно делать с разделом на этой точке и неделе (ADR-0038):
  // Право менять раздел решает сервер (can_edit): автор, старшая/заведующий,
  // сестра на открытой точке. Интерфейс его не пересчитывает (ADR-0038).
  function categoryState(catKey) {
    var req = (formSec && formSec.requests[catKey]) || null;
    var isClosed = !!(closed[currentBase] && closed[currentBase][catKey]);
    var status = req ? req.status : 'none';
    var canEdit = req ? req.can_edit !== false : true;
    var readOnly = isClosed || !canEdit;
    return {
      request: req,
      status: status,
      closed: isClosed,
      canEdit: canEdit,
      readOnly: readOnly,
      editable: !readOnly,
    };
  }

  // Точка целиком занята чужой сестрой (оба раздела, ADR-0038).
  function pointIsBusy() {
    return pointBusy(currentBase + '|' + currentPoint);
  }

  // Есть ли в форме хоть один раздел, который можно править.
  function hasEditableCategory() {
    return CATEGORIES.some(function (cat) { return categoryState(cat.key).editable; });
  }

  /* ── заявка: загрузка, отрисовка, сохранение, отправка ──────────── */

  // Загрузить заявки обоих разделов точки (два независимых GET).
  function loadForm() {
    if (!formSec) return;
    if (!currentPoint) {
      formSec.lines = [];
      formSec.requests = {};
      renderLines();
      setStatus('Выберите точку пополнения.');
      return;
    }
    formSec.requests = {};
    var jobs = CATEGORIES.map(function (cat) {
      var url = '/needs/api/request?base=' + encodeURIComponent(currentBase) +
        '&point=' + encodeURIComponent(currentPoint) +
        '&category=' + encodeURIComponent(cat.key) +
        '&week=' + encodeURIComponent(week);
      return apiFetch(url).then(function (req) {
        formSec.requests[cat.key] = req || null;
      }).catch(function (err) {
        if (err.status === 404) {
          formSec.requests[cat.key] = null; // заявки на эту неделю ещё нет
          return;
        }
        throw err;
      });
    });
    return Promise.all(jobs).then(function () {
      applyForm();
    }).catch(function (err) {
      showBanner('Ошибка загрузки заявки: ' + err.message, 'error');
    });
  }

  // Собрать строки обоих разделов в один список и отрисовать форму.
  function applyForm() {
    if (!formSec) return;
    var lines = [];
    CATEGORIES.forEach(function (cat) {
      var req = formSec.requests[cat.key];
      (req && req.lines ? req.lines : []).forEach(function (l) {
        lines.push({
          item: l.item,
          unit: l.unit || '',
          group: l.grp || '',
          category: cat.key,
          qty: l.qty || 0,
        });
      });
    });
    formSec.lines = lines;
    renderLines();
    renderStatus();
  }

  // Отрисовать общий список: Название | Группа | Ед. | Кол-во | ×.
  // Строки раздела, который отправлен или закрыт, показываются, но заперты.
  function renderLines() {
    if (!formSec) return;
    if (!formSec.lines.length) {
      formSec.linesTbody.innerHTML = '<tr><td colspan="5" class="empty">' +
        'Позиции не выбраны — найдите препарат поиском ниже.</td></tr>';
      syncControls();
      return;
    }
    var html = formSec.lines.map(function (line, i) {
      var readonly = categoryState(line.category).readOnly;
      var dis = readonly ? ' disabled' : '';
      var locked = readonly ? ' class="needs-line-locked"' : '';
      return '<tr' + locked + '>' +
        '<td>' + esc(line.item) + '</td>' +
        '<td><span class="needs-line-group">' + esc(line.group || CATEGORY_LABELS[line.category]) + '</span></td>' +
        '<td>' + esc(line.unit) + '</td>' +
        '<td><div class="needs-qty-stepper">' +
          '<button type="button" class="needs-qty-btn" data-i="' + i + '" data-delta="-1"' + dis + ' aria-label="Меньше">−</button>' +
          '<input type="number" inputmode="numeric" min="0" step="1" ' +
            'class="needs-qty" data-i="' + i + '" value="' +
            (line.qty > 0 ? line.qty : '0') + '"' + dis + '>' +
          '<button type="button" class="needs-qty-btn" data-i="' + i + '" data-delta="1"' + dis + ' aria-label="Больше">+</button>' +
          '</div></td>' +
        '<td><button type="button" class="needs-remove" data-i="' + i + '" ' +
          'aria-label="Удалить"' + dis + '>×</button></td>' +
        '</tr>';
    }).join('');
    formSec.linesTbody.innerHTML = html;
    syncControls();
  }

  // Включить/выключить управление формой: без точки — выключено, а если оба
  // раздела отправлены или закрыты, править нечего.
  function syncControls() {
    if (!formSec) return;
    var disabled = !currentPoint || !hasEditableCategory();
    [formSec.search, formSec.saveBtn, formSec.submitBtn].forEach(function (el) {
      if (el) el.disabled = disabled;
    });
    // «Открыть для дополнения» — старшей и заведующему, когда в точке уже есть
    // заявка и точка ещё не открыта (ADR-0038).
    var openBtn = formSec.root.querySelector('.needs-open');
    if (openBtn) {
      var meta = pointMeta[currentBase + '|' + currentPoint] || null;
      var anyRequest = CATEGORIES.some(function (cat) {
        return !!categoryState(cat.key).request;
      });
      openBtn.hidden = !(IS_FULL && currentPoint && anyRequest && !(meta && meta.opened));
    }
  }

  function setStatus(text) {
    if (formSec && formSec.status) formSec.status.textContent = text;
  }

  // Статус заявок точки по разделам: кто ведёт черновик, что отправлено.
  function renderStatus() {
    if (!formSec) return;
    var parts = CATEGORIES.map(function (cat) {
      var st = categoryState(cat.key);
      var text;
      if (!st.request) {
        text = st.closed ? 'закрыт, заявки нет' : 'заявки нет';
      } else if (st.status === 'sent') {
        text = st.canEdit ? 'отправлено (правка вернёт в черновик)' : 'отправлено';
      } else {
        var other = st.request.author_id && st.request.author_id !== MY_ID;
        if (st.canEdit) {
          text = 'черновик' + (other ? ' — открыт для дополнения' : '');
        } else {
          text = 'черновик — ведёт другая сестра, правка закрыта';
        }
      }
      if (st.closed) text += ' · раздел закрыт';
      return CATEGORY_LABELS[cat.key] + ': ' + text;
    });
    var meta = pointMeta[currentBase + '|' + currentPoint];
    if (meta && meta.opened) {
      parts.push('точка открыта для дополнения' +
        (meta.openedByName ? ' (' + meta.openedByName + ')' : ''));
    }
    setStatus(parts.join(' · '));
  }

  // Все строки формы для API: раздел называть не нужно — сервер разложит их
  // по группам препаратов и сохранит обе части (ADR-0037).
  function collectAllLines() {
    return formSec.lines.map(function (line, i) {
      var input = formSec.linesTbody.querySelector('.needs-qty[data-i="' + i + '"]');
      return { item: line.item, qty: input ? parseQty(input.value) : 0 };
    });
  }

  function postMixed(path) {
    return apiFetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        base: currentBase,
        point: currentPoint,
        week: week,
        lines: collectAllLines(),
      }),
    });
  }

  // «…: «Растворы» и «Медикаменты»» — какие разделы затронуты.
  function sectionsText(requests) {
    var names = [];
    CATEGORIES.forEach(function (cat) {
      if (requests && requests[cat.key]) names.push('«' + cat.label + '»');
    });
    return names.length ? ' ' + names.join(' и ') : '';
  }

  // Обновить индикацию точек и доску после изменения заявки.
  function afterChange() {
    if (IS_FULL && boardEl) loadBoard();
    return loadPointStatus();
  }

  // «Сохранить»: один запрос — сервер разложит строки по разделам.
  function saveDraft() {
    if (!formSec || !currentPoint) return;
    if (!formSec.lines.length) {
      showBanner('Сохранять нечего: найдите препарат и укажите количество.', 'warn');
      return;
    }
    formSec.saveBtn.disabled = true;
    postMixed('/needs/api/request/mixed').then(function (data) {
      if (!data) return;
      showBanner('Черновик сохранён' + sectionsText(data.requests) + '.', 'ok');
      return loadForm();
    }).then(afterChange).catch(function (err) {
      showApiError(null, err);
    }).then(function () {
      syncControls();
    });
  }

  // «Отправить»: сохраняет и отправляет разделы, представленные в форме.
  function submitRequest() {
    if (!formSec || !currentPoint) return;
    if (!formSec.lines.length) {
      showBanner('Отправлять нечего: найдите препарат и укажите количество.', 'warn');
      return;
    }
    formSec.submitBtn.disabled = true;
    postMixed('/needs/api/request/mixed/submit').then(function (res) {
      if (!res) return;
      var warnings = (res.warnings || []).filter(Boolean);
      var msg = 'Заявка отправлена' + sectionsText(res.requests) + '.';
      if (warnings.length) {
        msg += ' Предупреждение: ' + warnings.length +
          ' позиций с нулевым количеством: ' + warnings.join(', ') + '.';
      }
      showBanner(msg, warnings.length ? 'warn' : 'ok');
      return loadForm();
    }).then(afterChange).catch(function (err) {
      showApiError(null, err);
    }).then(function () {
      syncControls();
    });
  }

  // «Открыть для дополнения»: старшая размыкает точку для другой сестры
  // (ADR-0038). Отметка снимется сама, когда кто-то нажмёт «Сохранить» или
  // «Отправить».
  function openPointForEditing() {
    if (!IS_FULL || !currentPoint) return;
    var ok = window.confirm('Открыть точку «' + currentPoint + '» для дополнения ' +
      'другой сестрой? Дополнить её сможет любая сестра, пока не нажмёт ' +
      '«Сохранить» или «Отправить».');
    if (!ok) return;
    var btn = formSec.root.querySelector('.needs-open');
    if (btn) btn.hidden = true;
    apiFetch('/needs/api/open-point', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ base: currentBase, point: currentPoint, week: week }),
    }).then(function (data) {
      if (!data) return;
      showBanner('Точка открыта для дополнения — её может дополнить любая сестра.', 'ok');
      return loadForm();
    }).then(afterChange).catch(function (err) {
      showApiError(null, err);
    });
  }

  // Показать ошибку API понятным сообщением: 409 — «раздел закрыт»,
  // 403/400 — текст из ответа; закрытый раздел запоминаем (просмотр).
  function showApiError(catKey, err) {
    var label = catKey ? '«' + CATEGORY_LABELS[catKey] + '» ' : '';
    if (err.status === 409) {
      showBanner('Раздел ' + label + 'недели закрыт для базы «' +
        currentBase + '»: ' + err.message, 'error');
      if (catKey) {
        (closed[currentBase] = closed[currentBase] || {})[catKey] = true;
        renderLines();
        syncControls();
      } else {
        // Какой именно раздел закрыт, общая форма не знает — перечитываем
        // закрытия и перерисовываем строки по факту.
        loadClosures().then(function () {
          renderLines();
          renderStatus();
          syncControls();
        });
      }
    } else {
      showBanner('Ошибка: ' + err.message, 'error');
    }
  }

  /* ── поиск препаратов по каталогу (оба раздела сразу) ───────────── */

  // Поиск по всему каталогу: растворы и медикаменты в одном списке, раздел
  // виден в подписи позиции. Пустой запрос — весь каталог (список по фокусу).
  function searchMatches(q) {
    var needle = q.trim().toLowerCase();
    if (!needle) return catalog.allItems;
    return catalog.allItems.filter(function (item) {
      return item.name.toLowerCase().indexOf(needle) !== -1;
    });
  }

  function renderSearchResults(q) {
    if (!formSec) return;
    var matches = searchMatches(q);
    if (!matches.length) {
      formSec.results.hidden = true;
      formSec.results.innerHTML = '';
      return;
    }
    formSec.results.innerHTML = matches.map(function (item) {
      return '<button type="button" class="needs-search-item" ' +
        'data-item="' + esc(item.name) + '">' +
        '<span class="needs-search-name">' + esc(item.name) + '</span>' +
        '<span class="needs-search-meta">' + esc(item.unit) + ' · ' + esc(item.group) + '</span>' +
        '</button>';
    }).join('');
    formSec.results.hidden = false;
  }

  // Добавить позицию в список; дубль — фокус на количество. Раздел берётся из
  // группы препарата; если он отправлен или закрыт — предупреждаем.
  function addLine(itemName) {
    var found = catalog.allItems.find(function (i) { return i.name === itemName; });
    if (!found) return;
    var catKey = categoryOf(found.group);
    var state = categoryState(catKey);
    if (state.readOnly) {
      showBanner(state.closed
        ? 'Раздел «' + CATEGORY_LABELS[catKey] + '» закрыт для базы «' + currentBase + '» — правки запрещены.'
        : 'Раздел «' + CATEGORY_LABELS[catKey] + '» уже отправлен — попросите старшую сестру вернуть его в черновик.',
        'warn');
      return;
    }
    var idx = formSec.lines.findIndex(function (l) { return l.item === itemName; });
    if (idx === -1) {
      formSec.lines.push({
        item: itemName,
        unit: found.unit,
        group: found.group,
        category: catKey,
        qty: 1,
      });
      renderLines();
      idx = formSec.lines.length - 1;
    }
    var input = formSec.linesTbody.querySelector('.needs-qty[data-i="' + idx + '"]');
    if (input) { input.focus(); input.select(); }
  }

  /* ── доска старшей ──────────────────────────────────────────────── */

  var STATUS_LABEL = { none: 'нет заявки', draft: 'черновик', sent: 'отправлено' };

  // Винительный падеж для кнопки «Закрыть …» (ТЗ F6): Ленская → Ленскую.
  var BASE_ACCUSATIVE = { 'Ленская': 'Ленскую', 'Таймырская': 'Таймырскую' };
  function baseAccusative(base) { return BASE_ACCUSATIVE[base] || base; }

  // Доска: точки обеих баз по двум разделам со статусом, автором, закрытием
  // раздела. Ячейки API уже содержат category — группируем по разделам.
  function loadBoard() {
    if (!boardSolutionsEl) return;
    boardSolutionsEl.innerHTML = '<p class="empty">Загрузка…</p>';
    apiFetch('/needs/api/board?week=' + encodeURIComponent(week)).then(function (data) {
      if (!data) return;
      var cells = data.board || [];
      closed = {};
      cells.forEach(function (cell) {
        if (cell.is_closed) {
          (closed[cell.base] = closed[cell.base] || {})[cell.category] = true;
        }
      });
      var byBase = {};
      cells.forEach(function (cell) {
        (byBase[cell.base] = byBase[cell.base] || []).push(cell);
      });
      renderBoardSection(boardSolutionsEl, 'solutions', byBase);
      renderBoardSection(boardMedicamentsEl, 'medicaments', byBase);
      // Если выбранная точка попала в закрытый раздел — обновить режим формы.
      if (currentPoint) {
        renderLines();
        renderStatus();
      }
    }).catch(function (err) {
      if (boardSolutionsEl) boardSolutionsEl.innerHTML = '<p class="empty">Доска недоступна: ' + esc(err.message) + '</p>';
    });
  }

  // Доска: секция раздела — сетка точек обеих баз, кнопки закрытия/отчётов.
  function renderBoardSection(el, catKey, byBase) {
    if (!el) return;
    var html = '';
    Object.keys(catalog.bases).forEach(function (base) {
      var baseCells = (byBase[base] || []).filter(function (c) {
        return c.category === catKey;
      });
      var isClosed = !!(closed[base] && closed[base][catKey]);
      html += '<div class="needs-base">';
      html += '<h3>' + esc(base) +
        (isClosed ? ' <span class="needs-closed-badge">раздел закрыт</span>' : '') +
        '</h3>';
      if (!baseCells.length) {
        html += '<p class="empty">Точек в каталоге нет.</p>';
      } else {
        html += '<div class="needs-board-grid">';
        baseCells.forEach(function (cell) {
          var active = (cell.point === currentPoint && cell.base === currentBase)
            ? ' needs-board-active' : '';
          html += '<button type="button" class="needs-board-cell' + active + '" ' +
            'data-base="' + esc(cell.base) + '" data-point="' + esc(cell.point) + '">' +
            '<span class="needs-dot ' + esc(cell.status) + '"></span>' +
            '<span class="needs-cell-main">' +
            '<span class="needs-cell-point">' + esc(cell.point) + '</span>' +
            '<span class="needs-cell-author">' + esc(cell.author_name || STATUS_LABEL[cell.status]) + '</span>' +
            '</span>' +
            '</button>';
        });
        html += '</div>';
      }
      // Кнопки отчёта — строго по базе и разделу за текущую неделю.
      var q = 'base=' + encodeURIComponent(base) +
        '&category=' + encodeURIComponent(catKey) +
        '&week=' + encodeURIComponent(week);
      html += '<div class="needs-base-report">' +
        '<a class="btn" href="/needs/report.xlsx?' + q + '">Отчёт (xlsx)</a>' +
        '<a class="btn" href="/needs/report?' + q + '">Отчёт (просмотр)</a>' +
        '</div>';
      html += '<div class="needs-actions">';
      if (isClosed) {
        html += '<button type="button" class="btn needs-reopen" data-base="' + esc(base) +
          '" data-category="' + esc(catKey) + '">Открыть заново</button>';
      } else {
        html += '<button type="button" class="btn needs-close" data-base="' + esc(base) +
          '" data-category="' + esc(catKey) + '">Закрыть ' +
          esc(CATEGORY_LABELS[catKey].toLowerCase()) + ' · ' + baseAccusative(base) + '</button>';
      }
      html += '</div>';
      html += '</div>';
    });
    el.innerHTML = html;
  }

  // Переключить вкладку доски (растворы / медикаменты / аналитика).
  function setBoardTab(tabKey) {
    ['solutions', 'medicaments', 'analytics'].forEach(function (key) {
      var panel = document.getElementById('needs-board-' + key);
      if (panel) panel.hidden = (key !== tabKey);
      var tab = boardTabEls[key];
      if (tab) tab.classList.toggle('needs-tab-active', key === tabKey);
    });
  }

  // Клик по точке доски — открыть её в форме заявки (только у полных ролей,
  // где блок #needs-board есть; у медсестры boardEl отсутствует).
  if (boardEl) {
    boardEl.addEventListener('click', function (e) {
      var cell = e.target.closest('.needs-board-cell');
      if (cell) {
        selectPoint(cell.getAttribute('data-base'), cell.getAttribute('data-point'));
        return;
      }
      var closeBtn = e.target.closest('.needs-close');
      if (closeBtn) {
        closeBase(closeBtn.getAttribute('data-base'), closeBtn.getAttribute('data-category'));
        return;
      }
      var reopenBtn = e.target.closest('.needs-reopen');
      if (reopenBtn) {
        reopenBase(reopenBtn.getAttribute('data-base'), reopenBtn.getAttribute('data-category'));
        return;
      }
    });
  }

  // Клик по вкладке доски — переключить панель.
  Object.keys(boardTabEls).forEach(function (key) {
    boardTabEls[key].addEventListener('click', function () { setBoardTab(key); });
  });

  // Клик по карточке точки в сетке медсестры — выбрать её.
  if (pointsEl) {
    pointsEl.addEventListener('click', function (e) {
      var cell = e.target.closest('.needs-point-cell');
      if (!cell) return;
      selectPoint(cell.getAttribute('data-base'), cell.getAttribute('data-point'));
    });
  }

  // Закрыть неделю раздела для базы: подтверждение, POST /needs/api/close,
  // затем предупреждение со списком неотправивших точек из ответа.
  function closeBase(base, category) {
    var label = CATEGORY_LABELS[category];
    if (!window.confirm('Закрыть раздел «' + label + '» недели для базы «' + base +
      '»? Точки без отправленной заявки в отчёт не попадут.')) return;
    apiFetch('/needs/api/close', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ base: base, category: category, week: week }),
    }).then(function (data) {
      if (!data) return;
      var unsent = data.unsent_points || [];
      var msg = 'Раздел «' + label + '» недели для базы «' + base + '» закрыт.';
      if (unsent.length) {
        msg += ' Не отправили заявку: ' + unsent.join(', ') + '.';
      }
      showBanner(msg, unsent.length ? 'warn' : 'ok');
      (closed[base] = closed[base] || {})[category] = true;
      if (base === currentBase) {
        renderLines();
        renderStatus();
        syncControls();
      }
      loadBoard();
    }).catch(function (err) {
      showBanner('Ошибка закрытия недели: ' + err.message, 'error');
    });
  }

  // Открыть неделю раздела заново: POST /needs/api/reopen.
  function reopenBase(base, category) {
    var label = CATEGORY_LABELS[category];
    if (!window.confirm('Открыть раздел «' + label + '» недели для базы «' + base +
      '» заново? Правки и отправка снова станут доступны.')) return;
    apiFetch('/needs/api/reopen', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ base: base, category: category, week: week }),
    }).then(function (data) {
      if (!data) return;
      showBanner('Раздел «' + label + '» недели для базы «' + base + '» открыт заново.', 'ok');
      if (closed[base]) delete closed[base][category];
      if (base === currentBase) return loadForm();
    }).then(function () {
      loadBoard();
      loadPointStatus();
    }).catch(function (err) {
      showBanner('Ошибка переоткрытия недели: ' + err.message, 'error');
    });
  }

  /* ── события формы ──────────────────────────────────────────────── */

  if (formSec) {
    formSec.search.addEventListener('input', function () {
      renderSearchResults(formSec.search.value);
    });

    // Фокус на поиске — показать список (весь каталог или по текущему тексту).
    formSec.search.addEventListener('focus', function () {
      renderSearchResults(formSec.search.value);
    });

    // Клик по найденной позиции — добавить в список; фокус уходит в количество
    // (addLine сам фокусирует поле количества добавленной позиции).
    formSec.results.addEventListener('click', function (e) {
      var item = e.target.closest('.needs-search-item');
      if (!item) return;
      addLine(item.getAttribute('data-item'));
      formSec.search.value = '';
      formSec.results.hidden = true;
      formSec.results.innerHTML = '';
    });

    // Удаление позиции из списка.
    formSec.linesTbody.addEventListener('click', function (e) {
      var btn = e.target.closest('.needs-remove');
      if (!btn || btn.disabled) return;
      var i = parseInt(btn.getAttribute('data-i'), 10);
      if (isNaN(i) || i < 0 || i >= formSec.lines.length) return;
      formSec.lines.splice(i, 1);
      renderLines();
    });

    // Кнопки «− / +» количества: изменить значение и синхронизировать состояние.
    formSec.linesTbody.addEventListener('click', function (e) {
      var btn = e.target.closest('.needs-qty-btn');
      if (!btn || btn.disabled) return;
      var i = parseInt(btn.getAttribute('data-i'), 10);
      var delta = parseInt(btn.getAttribute('data-delta'), 10);
      if (isNaN(i) || i < 0 || i >= formSec.lines.length) return;
      var input = formSec.linesTbody.querySelector('.needs-qty[data-i="' + i + '"]');
      var qty = parseQty(input ? input.value : '0') + (isNaN(delta) ? 0 : delta);
      if (qty < 0) qty = 0;
      formSec.lines[i].qty = qty;
      if (input) input.value = qty;
    });

    // Ввод количества — синхронизировать в состояние строк, чтобы значения
    // не терялись при перерисовке (добавление строки, смена точки и т.п.).
    formSec.linesTbody.addEventListener('input', function (e) {
      if (!e.target.classList || !e.target.classList.contains('needs-qty')) return;
      var i = parseInt(e.target.getAttribute('data-i'), 10);
      if (isNaN(i) || i < 0 || i >= formSec.lines.length) return;
      formSec.lines[i].qty = parseQty(e.target.value);
    });

    // Enter в количестве — вернуть фокус на поиск препарата (следующая позиция).
    formSec.linesTbody.addEventListener('keydown', function (e) {
      if (e.key !== 'Enter' || !e.target.classList.contains('needs-qty')) return;
      e.preventDefault();
      formSec.search.focus();
    });

    formSec.saveBtn.addEventListener('click', function () { saveDraft(); });
    formSec.submitBtn.addEventListener('click', function () { submitRequest(); });

    // Открыть точку для дополнения — одна кнопка на точку (ADR-0038).
    var openBtn = formSec.root.querySelector('.needs-open');
    if (openBtn) openBtn.addEventListener('click', function () { openPointForEditing(); });
  }

  // Клик вне блока поиска — спрятать подсказки.
  if (formSec) {
    document.addEventListener('click', function (e) {
      if (formSec.results.hidden) return;
      if (!formSec.search.contains(e.target) && !formSec.results.contains(e.target)) {
        formSec.results.hidden = true;
      }
    });
  }

  /* ── запуск страницы /needs ─────────────────────────────────────── */

  loadCatalog().then(function () {
    loadClosures().then(function () {
      return loadPointStatus();
    }).then(function () {
      if (IS_FULL && boardEl) loadBoard();
    });
  });
})();
