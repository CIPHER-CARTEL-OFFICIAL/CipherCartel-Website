const app = document.querySelector('#app');
const homeView = document.querySelector('[data-view="home"]');
const innerViews = [...document.querySelectorAll('.inner-view')];
const mobileNav = document.querySelector('.mobile-nav');
const menuToggle = document.querySelector('.menu-toggle');

function closeMenu() {
  mobileNav.classList.remove('open');
  menuToggle.setAttribute('aria-expanded', 'false');
  menuToggle.setAttribute('aria-label', 'Open navigation');
}

let scheduleEventsTimelineUpdate = () => {};

function showRoute(route, shouldScroll = true) {
  const sectionRoute = route === 'events';
  const targetRoute = sectionRoute ? 'home' : route;
  const valid = targetRoute === 'home' || innerViews.some(view => view.dataset.view === targetRoute);
  if (!valid) return;
  homeView.hidden = targetRoute !== 'home';
  innerViews.forEach(view => {
    const selected = view.dataset.view === targetRoute;
    view.classList.toggle('active', selected);
    view.hidden = !selected;
  });
  document.querySelectorAll('[data-route]').forEach(link => {
    const isActive = link.dataset.route === route || (route === 'events' && link.dataset.route === 'events');
    link.classList.toggle('active', isActive);
    if (isActive) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  });
  closeMenu();
  if (targetRoute === 'home') requestAnimationFrame(scheduleEventsTimelineUpdate);
  if (shouldScroll) {
    if (sectionRoute) requestAnimationFrame(() => document.querySelector('#events')?.scrollIntoView({behavior:'smooth',block:'start'}));
    else window.scrollTo({top:0,behavior:'smooth'});
  }
}

document.addEventListener('click', event => {
  const link = event.target.closest('[data-route]');
  if (!link) return;
  event.preventDefault();
  const route = link.dataset.route;
  if (window.location.hash !== `#${route}`) history.pushState({route}, '', `#${route}`);
  showRoute(route);
});

window.addEventListener('popstate', () => showRoute(location.hash.slice(1) || 'home', false));
menuToggle.addEventListener('click', () => {
  const open = menuToggle.getAttribute('aria-expanded') !== 'true';
  menuToggle.setAttribute('aria-expanded', String(open));
  menuToggle.setAttribute('aria-label', open ? 'Close navigation' : 'Open navigation');
  mobileNav.classList.toggle('open', open);
});

const revealObserver = new IntersectionObserver(entries => {
  entries.forEach(entry => {
    if (!entry.isIntersecting) return;
    entry.target.classList.add('is-visible');
    revealObserver.unobserve(entry.target);
  });
}, {threshold:.12});
document.querySelectorAll('.reveal').forEach(node => revealObserver.observe(node));

const countAnimations = new WeakMap();
const countObserver = new IntersectionObserver(entries => {
  entries.forEach(entry => {
    if (!entry.isIntersecting) return;
    const node = entry.target;
    const start = performance.now();
    const duration = 1000;
    const update = now => {
      const target = Number(node.dataset.count || 0);
      const progress = Math.min(1, (now - start) / duration);
      const eased = 1 - Math.pow(1 - progress, 3);
      const rawDecimals = (String(target).split('.')[1] || '').length;
      const precision = Math.min(3, rawDecimals);
      node.textContent = precision ? (target * eased).toFixed(precision) : String(Math.round(target * eased)).padStart(2, '0');
      if (progress < 1) {
        countAnimations.set(node, requestAnimationFrame(update));
      } else {
        countAnimations.delete(node);
      }
    };
    countAnimations.set(node, requestAnimationFrame(update));
    countObserver.unobserve(node);
  });
}, {threshold:.7});
document.querySelectorAll('[data-count]').forEach(node => countObserver.observe(node));

const eventsTimelineScroll = document.querySelector('#events .timeline-scroll');
const eventsTimeline = eventsTimelineScroll?.querySelector('.timeline');
if (eventsTimelineScroll && eventsTimeline) {
  const timelineItems = [...eventsTimeline.querySelectorAll('.timeline-item')];
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  eventsTimeline.classList.add('is-scroll-ready');

  const sizeTimelineViewport = () => {
    if (homeView.hidden || timelineItems.length <= 3) return;
    const firstThreeHeight = timelineItems
      .slice(0, 3)
      .reduce((sum, item) => sum + item.getBoundingClientRect().height, 0);
    if (firstThreeHeight > 0) {
      eventsTimelineScroll.style.maxHeight = `${Math.ceil(firstThreeHeight)}px`;
    }
  };

  let timelineRaf = 0;
  const updateEventsTimeline = () => {
    timelineRaf = 0;
    if (homeView.hidden) return;
    sizeTimelineViewport();

    const maxScroll = Math.max(1, eventsTimelineScroll.scrollHeight - eventsTimelineScroll.clientHeight);
    const scrollRatio = Math.max(0, Math.min(1, eventsTimelineScroll.scrollTop / maxScroll));
    const atEnd = eventsTimelineScroll.scrollHeight <= eventsTimelineScroll.clientHeight + 2 || scrollRatio >= 0.96;
    eventsTimelineScroll.classList.toggle('is-at-end', atEnd);

    if (reducedMotion) {
      eventsTimeline.style.setProperty('--timeline-progress', '1');
      timelineItems.forEach((item, index) => {
        item.classList.add('is-in-view', 'is-reached');
        item.classList.toggle('is-current', index === timelineItems.length - 1);
      });
      return;
    }

    const scrollRect = eventsTimelineScroll.getBoundingClientRect();
    const timelineRect = eventsTimeline.getBoundingClientRect();
    const anchorY = scrollRect.top + scrollRect.height * (0.70 + 0.28 * scrollRatio);
    const lineTop = timelineRect.top + 11;
    const lineBottom = timelineRect.bottom - 15;
    const lineSpan = Math.max(1, lineBottom - lineTop);
    const progress = Math.max(0, Math.min(1, (anchorY - lineTop) / lineSpan));
    eventsTimeline.style.setProperty('--timeline-progress', progress.toFixed(4));

    const lineTipY = lineTop + progress * lineSpan;
    let currentIndex = -1;
    timelineItems.forEach((item, index) => {
      const itemRect = item.getBoundingClientRect();
      if (itemRect.top <= scrollRect.bottom - 20) item.classList.add('is-in-view');
      else if (itemRect.top >= scrollRect.bottom - 6) item.classList.remove('is-in-view');

      const dot = item.querySelector('.timeline-dot');
      const dotRect = dot ? dot.getBoundingClientRect() : itemRect;
      const dotCenterY = dotRect.top + dotRect.height / 2;
      const reached = progress > 0 && lineTipY >= dotCenterY - 2;
      item.classList.toggle('is-reached', reached);
      if (reached) currentIndex = index;
    });

    timelineItems.forEach((item, index) => {
      item.classList.toggle('is-current', index === currentIndex);
    });
  };

  scheduleEventsTimelineUpdate = () => {
    if (timelineRaf) return;
    timelineRaf = requestAnimationFrame(updateEventsTimeline);
  };

  eventsTimelineScroll.addEventListener('scroll', scheduleEventsTimelineUpdate, {passive: true});
  window.addEventListener('resize', scheduleEventsTimelineUpdate, {passive: true});
  if (document.fonts?.ready) document.fonts.ready.then(scheduleEventsTimelineUpdate);
  scheduleEventsTimelineUpdate();
}

document.querySelectorAll('[data-filter-group="writeups"] .filter').forEach(button => {
  button.addEventListener('click', () => {
    document.querySelectorAll('[data-filter-group="writeups"] .filter').forEach(item => item.classList.toggle('active', item === button));
    const category = button.dataset.filter;
    document.querySelectorAll('.inner-writeups [data-category]').forEach(card => {
      card.hidden = category !== 'all' && card.dataset.category !== category;
    });
  });
});

const resultsTable = document.querySelector('#results-table tbody');
if (resultsTable) {
  let resultRows = [...resultsTable.querySelectorAll('tr')];
  const manualRows = resultRows.filter(row => row.classList.contains('team-result') || row.classList.contains('college-entry'));
  const ratingByEvent = new Map(resultRows.filter(row => !manualRows.includes(row)).map(row => {
    const id = row.querySelector('.entry-event a')?.href.match(/\/event\/(\d+)/)?.[1];
    return [id, { value: Number(row.dataset.rating || 0), label: row.querySelector('.entry-rating span')?.textContent.trim() || Number(row.dataset.rating || 0).toFixed(3) }];
  }).filter(([id]) => id));
  const searchInput = document.querySelector('#results-search');
  const resultsCount = document.querySelector('#results-count');
  const updatedNote = document.querySelector('#results-updated');
  let resultSort = 'place';

  function updateResults() {
    const query = searchInput.value.trim().toLowerCase();
    const visible = resultRows.filter(row => (row.dataset.event || row.innerText).toLowerCase().includes(query));
    const hidden = resultRows.filter(row => !visible.includes(row));
    const direction = resultSort === 'place' ? 1 : -1;
    visible.sort((a, b) => (Number(a.dataset[resultSort] || 0) - Number(b.dataset[resultSort] || 0)) * direction);
    visible.forEach(row => row.hidden = false);
    hidden.forEach(row => row.hidden = true);
    resultsTable.replaceChildren(...visible, ...hidden);
    resultsCount.textContent = `Showing ${visible.length} of ${resultRows.length} results`;
  }

  function makeCell(className, text) {
    const cell = document.createElement('td');
    cell.className = className;
    if (text !== undefined) cell.textContent = text;
    return cell;
  }

  function makeLiveRow(item) {
    const eventId = String(item.event_id || '').replace(/\D/g, '');
    if (!eventId) return null;
    const row = document.createElement('tr');
    row.className = 'ctftime-entry';
    row.dataset.event = `${item.title} ${item.year} CTFtime ${item.place} ${item.points}`;
    row.dataset.place = String(item.place ?? 999999);
    row.dataset.ctf = String(Number(item.points) || 0);
    const ratingInfo = ratingByEvent.get(eventId);
    const rating = ratingInfo?.value;
    row.dataset.rating = Number.isFinite(rating) ? String(rating) : '-1';

    const rank = makeCell('entry-rank');
    const placeValue = Number(item.place) || 0;
    const place = document.createElement('strong');
    place.append(document.createTextNode(String(placeValue)));
    const suffix = document.createElement('sup');
    const lastTwo = placeValue % 100;
    suffix.textContent = lastTwo >= 11 && lastTwo <= 13 ? 'th' : ({1:'st',2:'nd',3:'rd'}[placeValue % 10] || 'th');
    place.append(suffix);
    const placeLabel = document.createElement('small');
    placeLabel.textContent = `of ${Number(item.participants || 0).toLocaleString()}`;
    rank.append(place, placeLabel);
    if (placeValue === 3) rank.classList.add('rank-third');
    else if (placeValue > 0 && placeValue <= 10) rank.classList.add('rank-top');

    const event = makeCell('entry-event');
    const link = document.createElement('a');
    link.href = `https://ctftime.org/event/${eventId}`;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.textContent = `${item.title} ↗`;
    const meta = document.createElement('div');
    meta.className = 'entry-meta';
    const source = document.createElement('span');
    source.className = 'tag';
    source.textContent = item.onsite === false ? 'ONLINE' : item.onsite === true ? 'ONSITE' : 'CTFTIME';
    const year = document.createElement('span');
    year.textContent = String(item.year);
    meta.append(source, year);
    event.append(link, meta);

    const points = makeCell('entry-score');
    points.append(document.createTextNode(Number(item.points || 0).toLocaleString()));
    const pointsLabel = document.createElement('small');
    pointsLabel.textContent = 'pts';
    points.append(pointsLabel);

    const ratingCell = makeCell('entry-rating');
    if (Number.isFinite(rating)) {
      const track = document.createElement('div');
      track.className = 'rating-track';
      const bar = document.createElement('i');
      bar.style.width = `${Math.max(0, Math.min(100, rating / 56.401 * 100))}%`;
      track.append(bar);
      const value = document.createElement('span');
      value.textContent = ratingInfo.label;
      ratingCell.append(track, value);
    } else ratingCell.textContent = '—';

    row.append(rank, event, points, ratingCell);
    return row;
  }

  function setLiveStat(key, value, prefix = '') {
    document.querySelectorAll(`[data-live-stat="${key}"]`).forEach(node => {
      const activeRaf = countAnimations.get(node);
      if (activeRaf) {
        cancelAnimationFrame(activeRaf);
        countAnimations.delete(node);
      }
      const display = value === undefined || value === null || value === '' ? '—' : (Number.isFinite(Number(value)) ? Number(value).toLocaleString(undefined, {maximumFractionDigits:3}) : String(value));
      const nodePrefix = node.closest('.stats') && (key === 'country' || key === 'world') ? '' : prefix;
      node.textContent = `${nodePrefix}${display}`;
      if (node.hasAttribute('data-count')) node.dataset.count = value ?? '0';
    });
  }

  function updateBestHighlights(items) {
    const best = [...items].filter(item => Number(item.place) > 0).sort((a,b) => Number(a.place)-Number(b.place)).slice(0,3);
    document.querySelectorAll('.podium-grid .finish-card').forEach((card,index) => {
      const item = best[index];
      if (!item) { card.hidden = true; return; }
      card.hidden = false;
      const id = String(item.event_id).replace(/\D/g,'');
      card.href = `https://ctftime.org/event/${id}`;
      const place = card.querySelector('.finish-place');
      const title = card.querySelector('.finish-detail b');
      const note = card.querySelector('.finish-detail small');
      place.textContent = `#${item.place}`;
      title.textContent = item.title;
      note.textContent = `${Number(item.points || 0).toLocaleString()} CTF POINTS · EVENT LEADERBOARD ↗`;
    });
    if (best[0]) {
      document.querySelector('[data-live-best-place]').textContent = `#${best[0].place}`;
      document.querySelector('[data-live-best-name]').textContent = `${best[0].title} · CTFtime`;
    }
  }

  const ctftimeRefreshInterval = 5 * 60 * 1000;
  let ctftimeRefreshInFlight = false;
  let lastCtftimeRefreshAttempt = 0;
  async function refreshCtftime() {
    if (ctftimeRefreshInFlight) return;
    ctftimeRefreshInFlight = true;
    lastCtftimeRefreshAttempt = Date.now();
    try {
      const year = new Date().getFullYear();
      const response = await fetch(`/api/ctftime?year=${year}`, {cache:'no-store'});
      if (!response.ok) throw new Error(`CTFtime sync returned ${response.status}`);
      const data = await response.json();
      const profile = data.profile?.rating?.[String(year)] || {};
      const liveRows = (data.results || []).map(makeLiveRow).filter(Boolean);
      if (!Array.isArray(data.results)) throw new Error('CTFtime did not return an event list');
      resultsTable.replaceChildren(...manualRows, ...liveRows);
      resultRows = [...manualRows, ...liveRows];
      setLiveStat('country', profile.country_place, '#');
      setLiveStat('world', profile.rating_place, '#');
      setLiveStat('events', data.results.length);
      setLiveStat('rating', profile.rating_points);
      updateBestHighlights(data.results);
      updateResults();
      const time = new Date(data.refreshed_at || Date.now()).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'});
      const refreshMinutes = Math.max(1, Math.round((data.refresh_interval_seconds || 300) / 60));
      updatedNote.textContent = `CTFtime synced ${time} · checks every ${refreshMinutes} min`;
    } catch (error) {
      updatedNote.textContent = 'Showing saved results · live CTFtime sync will retry automatically';
      console.warn('CTFtime results could not be refreshed:', error);
    } finally {
      ctftimeRefreshInFlight = false;
    }
  }

  searchInput.addEventListener('input', updateResults);
  document.querySelectorAll('.sort-button').forEach(button => {
    button.addEventListener('click', () => {
      resultSort = button.dataset.sort;
      document.querySelectorAll('.sort-button').forEach(item => item.classList.toggle('active', item === button));
      updateResults();
    });
  });
  updateResults();
  refreshCtftime();
  window.setInterval(refreshCtftime, ctftimeRefreshInterval);
  const refreshCtfIfStale = () => {
    if (document.visibilityState === 'visible' && Date.now() - lastCtftimeRefreshAttempt >= ctftimeRefreshInterval) refreshCtftime();
  };
  document.addEventListener('visibilitychange', refreshCtfIfStale);
  window.addEventListener('focus', refreshCtfIfStale);
}

document.querySelector('#contact-form').addEventListener('submit', async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const status = form.querySelector('.form-status');
  const submit = form.querySelector('[type="submit"]');
  const fields = new FormData(form);
  const payload = {
    name: String(fields.get('name') || '').trim(),
    email: String(fields.get('email') || '').trim(),
    topic: String(fields.get('topic') || 'Joining the team').trim(),
    message: String(fields.get('message') || '').trim(),
    website: String(fields.get('website') || '').trim()
  };
  submit.disabled = true;
  status.textContent = 'Sending your message…';
  try {
    const response = await fetch('/api/contact', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload)
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || 'Message could not be sent.');
    form.reset();
    status.textContent = 'Thanks — your message was sent to Cipher Cartel. We’ll reply to the email you provided.';
  } catch (error) {
    status.textContent = error.message || 'We could not send your message. Please email ciphercartelofficial@gmail.com directly.';
  } finally {
    submit.disabled = false;
  }
});

const initialRoute = location.hash.slice(1) || 'home';
showRoute(initialRoute, false);

const bgCanvas = document.querySelector('#bg-matrix');
if (bgCanvas) {
  const ctx = bgCanvas.getContext('2d');
  if (ctx) {
    const glyphs = '010101ABCDEF0123456789';
    const colSpacing = 24;
    const fontSize = 12;
    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    let width = 0;
    let height = 0;
    let columns = [];
    let rafId = 0;
    let lastTime = 0;

    const resetColumns = () => {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      width = window.innerWidth || document.documentElement.clientWidth;
      height = window.innerHeight || document.documentElement.clientHeight;
      bgCanvas.width = Math.floor(width * dpr);
      bgCanvas.height = Math.floor(height * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.fillStyle = '#050507';
      ctx.fillRect(0, 0, width, height);

      const count = Math.max(1, Math.ceil(width / colSpacing));
      columns = Array.from({length: count}, (_, i) => ({
        x: i * colSpacing + 6,
        y: Math.random() * height,
        speed: 48 + Math.random() * 68,
        stepAccumulator: 0,
        violet: Math.random() < 0.42
      }));
    };

    const drawFrame = dt => {
      ctx.fillStyle = 'rgba(5, 5, 7, 0.11)';
      ctx.fillRect(0, 0, width, height);
      ctx.font = `400 ${fontSize}px "DM Mono", monospace`;

      for (const col of columns) {
        col.stepAccumulator += col.speed * dt;
        if (col.stepAccumulator < fontSize + 4) continue;
        col.stepAccumulator = 0;
        col.y += fontSize + 4;

        const ch = glyphs[(Math.random() * glyphs.length) | 0];
        if (col.violet) {
          ctx.fillStyle = Math.random() < 0.2 ? 'rgba(177, 175, 255, 0.42)' : 'rgba(139, 140, 246, 0.24)';
        } else {
          ctx.fillStyle = Math.random() < 0.18 ? 'rgba(215, 215, 232, 0.26)' : 'rgba(145, 145, 170, 0.14)';
        }
        ctx.fillText(ch, col.x, col.y);

        if (col.y > height + 20 && Math.random() > 0.72) {
          col.y = -Math.random() * 140;
          col.violet = Math.random() < 0.42;
        }
      }
    };

    const loop = now => {
      rafId = 0;
      if (document.hidden) return;
      const dt = lastTime ? Math.min(0.1, (now - lastTime) / 1000) : 0.033;
      lastTime = now;
      drawFrame(dt);
      rafId = requestAnimationFrame(loop);
    };

    resetColumns();
    if (reducedMotion) {
      for (let i = 0; i < 18; i++) drawFrame(0.08);
    } else {
      rafId = requestAnimationFrame(loop);
      document.addEventListener('visibilitychange', () => {
        if (document.hidden) {
          if (rafId) cancelAnimationFrame(rafId);
          rafId = 0;
        } else if (!rafId) {
          lastTime = 0;
          rafId = requestAnimationFrame(loop);
        }
      });
    }
    window.addEventListener('resize', () => {
      resetColumns();
      if (reducedMotion) {
        for (let i = 0; i < 18; i++) drawFrame(0.08);
      }
    }, {passive: true});
  }
}
