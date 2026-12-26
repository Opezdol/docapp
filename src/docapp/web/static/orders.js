/* Раздел «Приказы»: вопрос, поиск по корпусу и карточки тем.
 * Общее (esc, apiFetch, banner) берётся из dc; своих копий здесь нет. */
(function () {
  'use strict';

  var app = document.getElementById('orders-app');
  if (!app) return;

  var esc = dc.esc;
  var CONFIG = window.ORDERS || {};
  var bannerEl = document.getElementById('orders-banner');
  var answerEl = document.getElementById('orders-answer');
  var tabs = document.querySelectorAll('.orders-tab');
  var searchResults = document.getElementById('orders-search-results');
  var searchSummary = document.getElementById('orders-search-summary');
  var topicsList = document.getElementById('orders-topics-list');

  function byId(id) {
    return document.getElementById(id);
  }

  function banner(message, kind) {
    dc.banner(bannerEl, message, kind);
  }

  function setView(view) {
    tabs.forEach(function (tab) {
      tab.classList.toggle('active', tab.getAttribute('data-view') === view);
    });
    ['ask', 'search', 'topics'].forEach(function (name) {
      var panel = byId('orders-view-' + name);
      if (panel) panel.hidden = name !== view;
    });
  }

  function populateOptions(select, rows, placeholder) {
    if (!select) return;
    var html = '<option value="">' + esc(placeholder) + '</option>';
    rows.forEach(function (row) {
      html += '<option value="' + esc(row.value) + '">' + esc(row.label) + '</option>';
    });
    select.innerHTML = html;
  }

  function applyMeta(meta) {
    var stats = meta.stats || {};
    var status = byId('orders-status');
    if (status) {
      if (stats.available && stats.orders) {
        status.className = 'orders-status';
        status.textContent = 'В корпусе: ' + stats.orders + ' приказов (действующих — ' +
          stats.active + ', отменённых — ' + stats.cancelled +
          (stats.cancelled_by_links ? ', из них по связям паспортов — ' + stats.cancelled_by_links : '') +
          '), тем — ' + stats.topics + '.';
      } else {
        status.className = 'orders-status orders-status-warn';
        status.textContent = 'Корпус пока не загружен' +
          (stats.error ? ': ' + stats.error : '') + '.';
      }
    }
    populateOptions(byId('orders-search-year'), (meta.years || []).map(function (year) {
      return { value: year, label: year };
    }), 'Все годы');
    populateOptions(byId('orders-search-topic'), (meta.topics || []).map(function (topic) {
      return { value: topic.slug, label: topic.title };
    }), 'Все темы');
  }

  function loadMeta() {
    return dc.apiFetch('/orders/api/meta').then(function (meta) {
      if (meta) applyMeta(meta);
    }).catch(function (error) {
      banner('Не удалось загрузить сведения о корпусе: ' + error.message, 'warn');
    });
  }

  function topicHtml(topic) {
    var orders = (topic.orders || []).map(function (order) {
      var text = esc(order.label) + (order.cancelled ? ' (отменён)' : '');
      if (order.cancelled) return '<span class="orders-topic-order">' + text + '</span>';
      return '<a class="orders-topic-order" href="/orders/passport/' +
        encodeURIComponent(order.slug) + '">' + text + '</a>';
    }).join(' · ');
    var sections = (topic.sections || []).map(function (section) {
      return '<details class="orders-topic-section"><summary>' + esc(section.section) +
        '</summary><div class="orders-topic-text">' + esc(section.body) + '</div></details>';
    }).join('');
    return '<article class="orders-topic">' +
      '<div class="orders-result-meta"><span class="orders-badge">тема</span> ' +
      '<span class="orders-topic-status">' + esc(topic.status || 'статус не указан') + '</span></div>' +
      '<h2>' + esc(topic.title) + '</h2>' +
      (orders ? '<p class="orders-topic-orders">Приказы: ' + orders + '</p>' : '') +
      sections + '</article>';
  }

  function renderTopics(data) {
    if (!topicsList) return;
    var topics = data.topics || [];
    if (!topics.length) {
      topicsList.innerHTML = '<p class="hint">Карточек тем пока нет.</p>';
      return;
    }
    topicsList.innerHTML = topics.map(topicHtml).join('');
  }

  function loadTopics() {
    return dc.apiFetch('/orders/api/topics').then(function (data) {
      if (data) renderTopics(data);
    }).catch(function (error) {
      if (topicsList) {
        topicsList.innerHTML = '<p class="orders-warning">Не удалось загрузить темы: ' +
          esc(error.message) + '</p>';
      }
    });
  }

  function resultOrders(hit) {
    var orders = hit.orders || [];
    if (!orders.length) return '';
    return '<div class="orders-result-orders">' + orders.map(function (order) {
      var label = esc(order.label) + (order.cancelled ? ' (отменён)' : '');
      if (order.cancelled) return label;
      return '<a href="/orders/passport/' + encodeURIComponent(order.slug) + '">' + label + '</a>';
    }).join(' · ') + '</div>';
  }

  function searchResultHtml(hit) {
    var kind = hit.kind === 'topic' ? 'тема' : (hit.kind === 'page' ? 'страница' : 'паспорт');
    var badges = '<span class="orders-badge">' + esc(kind) + '</span>';
    if (hit.status) badges += ' <span class="orders-topic-status">' + esc(hit.status) + '</span>';
    if (hit.cancelled) badges += ' <span class="orders-badge orders-badge-cancelled" title="' +
      esc(hit.cancelled_note || '') + '">отменён</span>';
    if (hit.kind === 'page') badges += ' <span class="orders-badge">стр. ' + esc(hit.page) + '</span>';
    var title = hit.url
      ? '<a href="' + esc(hit.url) + '">' + esc(hit.title) + '</a>'
      : esc(hit.title);
    var text = String(hit.text || '');
    if (text.length > 800) text = text.slice(0, 800) + '…';
    return '<article class="orders-result">' +
      '<div class="orders-result-meta">' + badges + '</div>' +
      '<h3>' + title + (hit.section ? ' · ' + esc(hit.section) : '') + '</h3>' +
      resultOrders(hit) +
      '<div class="orders-snippet">' + esc(text) + '</div>' +
      '</article>';
  }

  function renderSearch(data) {
    var items = data.items || [];
    if (searchSummary) {
      searchSummary.textContent = items.length
        ? 'Найдено фрагментов: ' + items.length
        : 'Ничего не найдено.';
    }
    if (searchResults) {
      searchResults.innerHTML = items.map(searchResultHtml).join('');
    }
  }

  function submitSearch(event) {
    if (event) event.preventDefault();
    var query = byId('orders-search-query');
    var year = byId('orders-search-year');
    var number = byId('orders-search-number');
    var topic = byId('orders-search-topic');
    var active = byId('orders-search-active');
    var params = new URLSearchParams();
    params.set('q', query ? query.value.trim() : '');
    if (year && year.value) params.set('year', year.value);
    if (number && number.value.trim()) params.set('number', number.value.trim());
    if (topic && topic.value) params.set('topic', topic.value);
    if (active && active.checked) params.set('only_active', 'true');
    if (searchSummary) searchSummary.textContent = 'Ищу…';
    dc.apiFetch('/orders/api/search?' + params.toString()).then(function (data) {
      if (data) renderSearch(data);
    }).catch(function (error) {
      if (searchSummary) searchSummary.textContent = 'Ошибка поиска: ' + error.message;
    });
  }

  function foundHtml(found) {
    if (!found || !found.length) return '';
    var items = found.map(function (item) {
      var label = (item.order_label || item.title || '') +
        (item.section ? ' · ' + item.section : '') +
        (item.page ? ', стр. ' + item.page : '');
      if (item.url) {
        return '<li><a href="' + esc(item.url) + '">' + esc(label) + '</a></li>';
      }
      return '<li>' + esc(label) + '</li>';
    }).join('');
    return '<details class="orders-found"><summary>Что искали (' + found.length +
      ')</summary><ul>' + items + '</ul></details>';
  }

  function pointHtml(point) {
    var direct = point['цитата_проверена'] === true;
    var byValues = point['проверена_по_значениям'] === true;
    var confirmed = direct || byValues;
    var badge = confirmed
      ? (byValues && !direct ? 'сверено по значениям' : 'цитата подтверждена')
      : 'цитата не подтверждена';
    var number = point['приказ_номер'] || '';
    var date = point['приказ_дата'] || '';
    var page = point['страница'];
    var slug = point['order_slug'] || '';
    var reference = number
      ? '№ ' + esc(number) + (date ? ' от ' + esc(date) : '') +
        (page !== null && page !== undefined && page !== '' ? ', стр. ' + esc(page) : '')
      : esc(point['приказ'] || '');
    if (slug) {
      reference = '<a href="/orders/passport/' + encodeURIComponent(slug) + '">' +
        reference + '</a>';
    }
    var quote = point['цитата'] || '';
    var warning = point['предупреждение'] || '';
    return '<article class="orders-point ' +
      (confirmed ? 'orders-point-ok' : 'orders-point-bad') + '">' +
      '<div class="orders-point-head"><span class="orders-badge ' +
      (confirmed ? 'orders-badge-ok' : 'orders-badge-cancelled') + '">' +
      esc(badge) + '</span> <span class="orders-reference">' + reference + '</span></div>' +
      '<p class="orders-claim">' + esc(point['утверждение'] || '') + '</p>' +
      (quote ? '<blockquote>' + esc(quote) + '</blockquote>' : '') +
      (warning ? '<div class="orders-warning">' + esc(warning) + '</div>' : '') +
      '</article>';
  }

  function answerHtml(data) {
    var inCorpus = data['в_корпусе'] === true;
    var html = '';
    if (!inCorpus) {
      html += '<div class="orders-verdict orders-verdict-none">В корпусе ответа нет.</div>';
      html += foundHtml(data['найдено']);
      return html;
    }
    html += '<div class="orders-verdict">Ответ по корпусу</div>';
    html += '<div class="orders-answer-text">' +
      esc(data['ответ'] || '').replace(/\n/g, '<br>') + '</div>';
    if (data['дефект']) {
      html += '<div class="orders-warning">' + esc(data['предупреждение'] ||
        'В ответе нет подтверждённых цитат — это дефект.') + '</div>';
    }
    var points = data['пункты'] || [];
    html += '<h3>Источники</h3>';
    if (!points.length) {
      html += '<p class="orders-warning">Модель не привела ни одного пункта с цитатой.</p>';
    } else {
      html += points.map(pointHtml).join('');
    }
    html += '<p class="hint">Цитат подтверждено: ' + esc(data['цитат_ок'] || 0) +
      ', не подтверждено: ' + esc(data['цитат_битых'] || 0) + '.</p>';
    html += foundHtml(data['найдено']);
    return html;
  }

  function submitAsk(event) {
    if (event) event.preventDefault();
    var input = byId('orders-question');
    var button = byId('orders-ask-button');
    var question = input ? input.value.trim() : '';
    if (!question) return;
    if (answerEl) answerEl.innerHTML = '<p class="hint">Ищу по корпусу и проверяю цитаты…</p>';
    if (button) button.disabled = true;
    dc.apiFetch('/orders/ask', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question: question })
    }).then(function (data) {
      if (data && answerEl) answerEl.innerHTML = answerHtml(data);
    }).catch(function (error) {
      if (answerEl) {
        answerEl.innerHTML = '<div class="orders-warning">Не удалось получить ответ: ' +
          esc(error.message) + '</div>';
      }
    }).then(function () {
      if (button) button.disabled = false;
    });
  }

  function reloadBase() {
    if (!CONFIG.isHead) return;
    if (typeof window.confirm === 'function' &&
        !window.confirm('Перечитать корпус приказов из файлов?')) return;
    dc.apiFetch('/orders/api/reload', { method: 'POST' }).then(function (data) {
      if (data) {
        banner('База перечитана: приказов — ' + (data.orders || 0) +
          ', отмен по связям паспортов — ' + (data.cancelled_by_links || 0) + '.', 'ok');
        loadMeta();
        loadTopics();
      }
    }).catch(function (error) {
      banner('Не удалось обновить базу: ' + error.message, 'warn');
    });
  }

  tabs.forEach(function (tab) {
    tab.addEventListener('click', function () {
      setView(tab.getAttribute('data-view') || 'ask');
    });
  });
  var askForm = byId('orders-ask-form');
  if (askForm) askForm.addEventListener('submit', submitAsk);
  var searchForm = byId('orders-search-form');
  if (searchForm) searchForm.addEventListener('submit', submitSearch);
  var reloadButton = byId('orders-reload');
  if (reloadButton) reloadButton.addEventListener('click', reloadBase);

  loadMeta();
  loadTopics();
})();
