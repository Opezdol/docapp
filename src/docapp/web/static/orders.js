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
  var historyList = document.getElementById('orders-history-list');
  var historySummary = document.getElementById('orders-history-summary');
  var historyForm = document.getElementById('orders-history-form');
  var statsResult = document.getElementById('orders-stats-result');
  var statsForm = document.getElementById('orders-stats-form');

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
    ['ask', 'search', 'topics', 'history', 'stats'].forEach(function (name) {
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

  // ── история ответов и комментарии (ADR-0047) ──────────────────────

  function markLabel(mark) {
    if (mark === 'ok') return 'ок';
    return mark || '';
  }

  function fmtDateTime(value) {
    var text = String(value || '');
    if (text.length >= 16) return text.slice(0, 16).replace('T', ' ');
    return text.replace('T', ' ');
  }

  function fmtNum(value) {
    if (value === null || value === undefined || value === '') return '—';
    var number = Number(value);
    if (!isFinite(number)) return '—';
    return String(Math.round(number * 100) / 100);
  }

  function pct(value) {
    return fmtNum(Number(value || 0) * 100) + '%';
  }

  function markBadge(mark) {
    if (!mark) return '';
    var cls = mark === 'ошибка' ? ' orders-badge-cancelled'
      : (mark === 'ok' ? ' orders-badge-ok' : '');
    return ' <span class="orders-badge' + cls + '">' + esc(markLabel(mark)) + '</span>';
  }

  function commentHtml(comment) {
    return '<li class="orders-comment">' +
      '<div class="orders-comment-meta"><b>' +
      esc(comment.employee || ('Сотрудник #' + comment.employee_id)) + '</b> · ' +
      esc(fmtDateTime(comment.created_at)) + markBadge(comment.mark) + '</div>' +
      '<div class="orders-comment-text">' +
      esc(comment.text || '').replace(/\n/g, '<br>') + '</div></li>';
  }

  function commentFormHtml(item) {
    return '<form class="orders-comment-form" data-answer-id="' + esc(item.id) + '">' +
      '<label class="orders-label">Комментарий' +
      '<textarea name="text" rows="2" maxlength="2000" required></textarea></label>' +
      '<label class="orders-label">Метка' +
      '<select name="mark"><option value="">без метки</option>' +
      '<option value="ok">ок</option>' +
      '<option value="неточно">неточно</option>' +
      '<option value="ошибка">ошибка</option></select></label>' +
      '<button type="submit" class="btn">Добавить комментарий</button>' +
      '</form>';
  }

  function historyCard(item) {
    var badges = item.in_corpus
      ? '<span class="orders-badge orders-badge-ok">ответ по корпусу</span>'
      : '<span class="orders-badge orders-badge-cancelled">в корпусе нет</span>';
    if (item.defect) badges += ' <span class="orders-badge orders-badge-cancelled">дефект</span>';
    if (item.error) badges += ' <span class="orders-badge orders-badge-cancelled">ошибка</span>';

    var meta = [
      esc(item.employee || ('Сотрудник #' + item.employee_id)),
      esc(fmtDateTime(item.created_at)),
      'токены: ' + esc(fmtNum(item.prompt_tokens)) + ' / ' + esc(fmtNum(item.completion_tokens))
    ];
    if (item.cost_rub !== null && item.cost_rub !== undefined) {
      meta.push('стоимость: ' + esc(fmtNum(item.cost_rub)) + ' ₽');
    }
    if (item.latency_ms !== null && item.latency_ms !== undefined) {
      meta.push('задержка: ' + esc(fmtNum(item.latency_ms)) + ' мс');
    }
    meta.push('комментариев: ' + esc(fmtNum(item.comment_count || 0)));

    var citations = item.citations || [];
    var sources = citations.length
      ? '<details class="orders-history-citations"><summary>Цитаты (' +
        citations.length + ')</summary>' + citations.map(pointHtml).join('') + '</details>'
      : '';
    var errorHtml = item.error
      ? '<div class="orders-warning">Ошибка: ' + esc(item.error) + '</div>'
      : '';
    var comments = item.comments || [];
    var commentsHtml = comments.length
      ? '<ul class="orders-comments">' + comments.map(commentHtml).join('') + '</ul>'
      : '<p class="hint">Комментариев пока нет.</p>';
    var lastMark = item.last_mark
      ? ' <span class="orders-badge">последняя метка: ' + esc(markLabel(item.last_mark)) + '</span>'
      : '';

    return '<article class="orders-history-card" data-answer-id="' + esc(item.id) + '">' +
      '<div class="orders-result-meta">' + badges +
      ' · ' + esc(item.model || 'модель не указана') +
      (item.provider ? ' / ' + esc(item.provider) : '') + lastMark + '</div>' +
      '<h3>' + esc(item.question || '') + '</h3>' +
      '<div class="orders-result-meta">' + meta.join(' · ') + '</div>' +
      errorHtml +
      (item.answer ? '<div class="orders-answer-text">' +
        esc(item.answer).replace(/\n/g, '<br>') + '</div>' : '') +
      sources +
      '<div class="orders-comments-block"><h4>Комментарии (' +
      comments.length + ')</h4>' + commentsHtml + commentFormHtml(item) + '</div>' +
      '</article>';
  }

  function historyParams() {
    var params = new URLSearchParams();
    var from = byId('orders-history-from');
    var to = byId('orders-history-to');
    var employee = byId('orders-history-employee');
    var comments = byId('orders-history-comments');
    var error = byId('orders-history-error');
    if (from && from.value) params.set('date_from', from.value);
    if (to && to.value) params.set('date_to', to.value);
    if (employee && employee.value) params.set('employee_id', employee.value);
    if (comments && comments.checked) params.set('has_comments', 'true');
    if (error && error.checked) params.set('mark', 'ошибка');
    params.set('limit', '50');
    return params;
  }

  function renderHistory(data) {
    var items = (data && data.items) || [];
    var total = data && data.total !== undefined ? data.total : items.length;
    if (historySummary) {
      historySummary.textContent = total
        ? 'Показано ' + items.length + ' из ' + total + ' ответов.'
        : 'За выбранный период ответов нет.';
    }
    if (historyList) {
      historyList.innerHTML = items.length
        ? items.map(historyCard).join('')
        : '<p class="hint">Ответов нет.</p>';
    }
  }

  function loadHistory() {
    if (!historyList) return null;
    if (historySummary) historySummary.textContent = 'Загружаю историю…';
    return dc.apiFetch('/orders/api/history?' + historyParams().toString()).then(function (data) {
      if (data) renderHistory(data);
      return data;
    }).catch(function (error) {
      if (historySummary) historySummary.textContent = 'Ошибка истории: ' + error.message;
    });
  }

  function submitHistory(event) {
    if (event) event.preventDefault();
    loadHistory();
  }

  function resetHistory() {
    ['orders-history-from', 'orders-history-to', 'orders-history-employee'].forEach(function (id) {
      var field = byId(id);
      if (field) field.value = '';
    });
    ['orders-history-comments', 'orders-history-error'].forEach(function (id) {
      var check = byId(id);
      if (check) check.checked = false;
    });
    loadHistory();
  }

  function submitComment(event) {
    var form = event && event.target;
    if (!form || !form.classList || !form.classList.contains('orders-comment-form')) return;
    event.preventDefault();
    var answerId = form.getAttribute('data-answer-id');
    var textField = form.querySelector('textarea[name="text"]');
    var markField = form.querySelector('select[name="mark"]');
    var text = textField ? textField.value.trim() : '';
    if (!text) {
      banner('Текст комментария обязателен', 'warn');
      if (textField) textField.focus();
      return;
    }
    var button = form.querySelector('button[type="submit"]');
    if (button) button.disabled = true;
    dc.apiFetch('/orders/api/history/' + encodeURIComponent(answerId) + '/comments', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: text, mark: markField ? markField.value : '' })
    }).then(function () {
      banner('Комментарий сохранён', 'ok');
      loadHistory();
    }).catch(function (error) {
      banner('Не удалось сохранить комментарий: ' + error.message, 'warn');
      if (button) button.disabled = false;
    });
  }

  // ── статистика за месяц (ADR-0047) ───────────────────────────────

  function statCard(label, value, note) {
    return '<div class="orders-stat">' +
      '<div class="orders-stat-value">' + esc(value) + '</div>' +
      '<div class="orders-stat-label">' + esc(label) + '</div>' +
      (note ? '<div class="orders-stat-note">' + esc(note) + '</div>' : '') +
      '</div>';
  }

  function statTable(headers, rows) {
    if (!rows.length) return '<p class="hint">Нет данных за выбранный месяц.</p>';
    var head = '<tr>' + headers.map(function (header) {
      return '<th>' + esc(header) + '</th>';
    }).join('') + '</tr>';
    var body = rows.map(function (row) {
      return '<tr>' + row.map(function (cell) {
        return '<td>' + cell + '</td>';
      }).join('') + '</tr>';
    }).join('');
    return '<div class="orders-table-wrap"><table class="orders-stats-table">' +
      '<thead>' + head + '</thead><tbody>' + body + '</tbody></table></div>';
  }

  function renderStats(stats) {
    if (!stats) return;
    var html = '<div class="orders-stats-head"><h2>Статистика за ' +
      esc(stats.label || stats.month) + '</h2>' +
      '<span class="hint">' + esc(stats.date_from || '') + ' — ' +
      esc(stats.date_to || '') + '</span></div>';

    html += '<div class="orders-stats-grid">';
    html += statCard('Вопросов', fmtNum(stats.questions));
    html += statCard('Уникальных сотрудников', fmtNum(stats.unique_employees));
    html += statCard('Вопросов на сотрудника', fmtNum(stats.questions_per_employee));
    html += statCard('Доля «в корпусе нет»', pct(stats.not_in_corpus_share),
      fmtNum(stats.not_in_corpus) + ' из ' + fmtNum(stats.questions));
    html += statCard('Доля ответов с дефектом', pct(stats.defect_share));
    html += statCard('Токены вход', fmtNum(stats.prompt_tokens));
    html += statCard('Токены выход', fmtNum(stats.completion_tokens));
    html += statCard('Стоимость, ₽', fmtNum(stats.cost_total),
      'средняя на вопрос: ' + fmtNum(stats.cost_avg) + ' ₽');
    html += statCard('Задержка, мс', fmtNum(stats.latency_avg_ms),
      'средняя; максимум — ' + fmtNum(stats.latency_max_ms) + ' мс');
    html += statCard('Комментариев', fmtNum(stats.comments));
    html += statCard('Ответов с меткой «ошибка»', fmtNum(stats.answers_error));
    html += statCard('Ответов с меткой «неточно»', fmtNum(stats.answers_inaccurate));
    html += '</div>';

    html += '<h3>Интересность</h3><div class="orders-stats-grid">';
    html += statCard('Уникальных вопрошающих', fmtNum(stats.unique_askers));
    html += statCard('Доля вернувшихся', pct(stats.returning_share),
      'вернулось: ' + fmtNum(stats.returning_askers));
    html += statCard('Вопросов в день', fmtNum(stats.questions_per_day),
      'активных дней: ' + fmtNum(stats.active_days));
    html += '</div>';

    html += '<h3>По дням</h3>' + statTable(
      ['Дата', 'Вопросов', 'Вне корпуса', 'Дефектов', 'Токены вход',
       'Токены выход', '₽', 'Комментариев'],
      (stats.by_day || []).map(function (day) {
        return [
          esc(day.date), fmtNum(day.questions), fmtNum(day.not_in_corpus),
          fmtNum(day.defects), fmtNum(day.prompt_tokens),
          fmtNum(day.completion_tokens), fmtNum(day.cost_total),
          fmtNum(day.comments)
        ];
      })
    );

    html += '<h3>По сотрудникам</h3>' + statTable(
      ['Сотрудник', 'Вопросов', 'Вне корпуса', 'Дефектов', 'Токены вход',
       'Токены выход', '₽', 'Комментариев'],
      (stats.by_employee || []).map(function (person) {
        return [
          esc(person.employee || ('Сотрудник #' + person.employee_id)),
          fmtNum(person.questions), fmtNum(person.not_in_corpus),
          fmtNum(person.defects), fmtNum(person.prompt_tokens),
          fmtNum(person.completion_tokens), fmtNum(person.cost_total),
          fmtNum(person.comments)
        ];
      })
    );

    if (statsResult) statsResult.innerHTML = html;
  }

  function loadStats() {
    if (!statsResult) return null;
    var month = byId('orders-stats-month');
    var params = new URLSearchParams();
    if (month && month.value) params.set('month', month.value);
    statsResult.innerHTML = '<p class="hint">Считаю статистику…</p>';
    return dc.apiFetch('/orders/api/stats?' + params.toString()).then(function (stats) {
      if (stats) renderStats(stats);
      return stats;
    }).catch(function (error) {
      statsResult.innerHTML = '<p class="orders-warning">Не удалось получить статистику: ' +
        esc(error.message) + '</p>';
    });
  }

  function submitStats(event) {
    if (event) event.preventDefault();
    loadStats();
  }

  if (historyForm) historyForm.addEventListener('submit', submitHistory);
  if (historyList) historyList.addEventListener('submit', submitComment);
  var historyReset = byId('orders-history-reset');
  if (historyReset) historyReset.addEventListener('click', resetHistory);
  if (statsForm) statsForm.addEventListener('submit', submitStats);

  tabs.forEach(function (tab) {
    tab.addEventListener('click', function () {
      var view = tab.getAttribute('data-view') || 'ask';
      setView(view);
      if (view === 'history') loadHistory();
      if (view === 'stats') loadStats();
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
