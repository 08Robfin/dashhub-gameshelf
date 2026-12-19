const { html, hooks, state, registerWidget, run, Icon, Empty, openSheet, closeSheet, t, locale, editing, useCoverGrid } = window.DashHub;

const gameshelf = () => state.value.gameshelf;
const cover = (id) => `/p/gameshelf/cover?v=3&id=${encodeURIComponent(id)}`;
const day = (ts) => new Date(ts * 1000).toLocaleDateString(locale(), { day: "numeric", month: "short", year: "numeric" });

function Cover({ game, cls }) {
  return html`
    <span class=${`gameshelf-cover ${cls ?? ""}`} aria-hidden="true">
      <span class="gameshelf-cover-name"><${Icon} name="gamepad" size=${30} /><br />${game.name}</span>
      <img key=${game.id} src=${cover(game.id)} alt="" loading="eager" decoding="async" onError=${(e) => e.currentTarget.style.display = "none"} />
      <b class="gameshelf-source">${game.source}</b>
    </span>`;
}

const launch = (w, game) => !editing.value && run(w, "gameshelf.launch", { game: game.id });

function useDetails(id) {
  const [page, setPage] = hooks.useState({});
  hooks.useEffect(() => {
    const abort = new AbortController();
    fetch(`/p/gameshelf/details?${new URLSearchParams({ id, lang: locale().split("-")[0] })}`, { signal: abort.signal })
      .then((r) => (r.ok ? r.json() : {}))
      .then((p) => setPage(p ?? {}), () => {});
    return () => abort.abort();
  }, [id]);
  return page;
}

// The cover drawn at 8×12 and stretched gives a soft blur: a CSS blur on a layer this large breaks in WebKitGTK.
function Backdrop({ id }) {
  const canvas = hooks.useRef(null);
  hooks.useEffect(() => {
    const img = new Image();
    img.onload = () => canvas.current?.getContext("2d").drawImage(img, 0, 0, 8, 12);
    img.src = cover(id);
  }, [id]);
  return html`<canvas class="gameshelf-backdrop" width="8" height="12" ref=${canvas} aria-hidden="true" />`;
}

const playtime = (m) => m < 60
  ? t("gameshelf.n_minutes", { n: m })
  : t("gameshelf.n_hours", { n: (m / 60).toLocaleString(locale(), { maximumFractionDigits: m < 600 ? 1 : 0 }) });

function Stat({ icon, label, value, children }) {
  return html`
    <li class="gameshelf-stat">
      <${Icon} name=${icon} size=${22} />
      <span><small>${label}</small><b>${value}</b>${children}</span>
    </li>`;
}

function Achievements({ a }) {
  return html`
    <section class="gameshelf-ach">
      <h3>${t("gameshelf.achievements")} <span>${a.done}/${a.total}</span></h3>
      <ul>
        ${a.list.map((x, i) => html`
          <li key=${i} class=${x.done ? "" : "locked"}>
            ${x.image ? html`<img src=${x.image} alt="" loading="lazy" referrerpolicy="no-referrer" onError=${(e) => e.currentTarget.style.display = "none"} />` : html`<${Icon} name="trophy" size=${26} />`}
            <span><b data-fit="0.8">${x.name}</b><small>${x.text}</small></span>
          </li>`)}
      </ul>
    </section>`;
}

function GameSheet({ w, id, close }) {
  const s = gameshelf() ?? {};
  const page = useDetails(id);
  const game = (state.value.gameshelf_library ?? []).find((g) => g.id === id);
  if (!game) return html`<div class="sheet-body"><h2 class="sheet-title">${t("gameshelf.no_longer_installed")}</h2></div>`;
  const running = s.running_id === game.id;
  const ach = page.achievements;
  const meta = [game.source === "Local" ? "Windows · Local EXE" : game.source + " · Windows", page.released && t("gameshelf.released_on", { date: page.released }), page.developer && t("gameshelf.by_developer", { name: page.developer })].filter(Boolean);
  return html`
    <div class="sheet-body gameshelf-game">
      <${Backdrop} id=${game.id} />
      <div class="gameshelf-side">
        <${Cover} game=${game} cls="gameshelf-game-cover" />
        <ul class="gameshelf-stats">
          ${(game.source === "Steam" || game.last > 0) && html`<${Stat} icon="history" label=${t("gameshelf.last_played")}
            value=${running ? t("gameshelf.playing_now") : game.last ? day(game.last) : t("gameshelf.never_played")} />`}
          ${game.minutes > 0 && html`<${Stat} icon="clock" label=${t("gameshelf.play_time")} value=${playtime(game.minutes)} />`}
          ${ach && html`
            <${Stat} icon="trophy" label=${t("gameshelf.achievements")} value=${`${ach.done}/${ach.total}`}>
              <i class="gameshelf-progress"><i style=${{ width: `${(ach.done / ach.total) * 100}%` }} /></i>
            <//>`}
          ${game.size > 0 && html`<${Stat} icon="download" label=${t("gameshelf.size")} value=${t("gameshelf.n_gb", { n: game.size.toLocaleString(locale()) })} />`}
          ${game.state !== "ready" && html`<${Stat} icon="download" label=${t(`gameshelf.game_${game.state}`)} value=${game.progress != null ? `${Math.round(game.progress * 100)}%` : "…"} />`}
        </ul>
      </div>
      <div class="gameshelf-game-text">
        <h2 class="sheet-title">${game.name}</h2>
        ${running
          ? html`<button class="gameshelf-play gameshelf-stop" onClick=${() => !editing.value && run(w, "gameshelf.stop", { game: game.id })}>
              <${Icon} name="stop" size=${26} />${t("gameshelf.stop")}
            </button>`
          : html`<button class="gameshelf-play" onClick=${() => { launch(w, game); (close ?? closeSheet)(); }}>
              <${Icon} name="play" size=${26} />${t("gameshelf.play")}
            </button>`}
        <div class="gameshelf-about">
          ${(page.score || page.genres?.length > 0) && html`
            <ul class="gameshelf-tags">
              ${page.score && html`<li class="gameshelf-score">Metacritic ${page.score}</li>`}
              ${(page.genres ?? []).map((g) => html`<li key=${g}>${g}</li>`)}
            </ul>`}
          ${meta.length > 0 && html`<p class="gameshelf-meta">${meta.join(" · ")}</p>`}
          <p>${page.text || (game.source === "Local" ? "Open " + game.name + " directly from this PC." : game.name + " is installed on this PC. Play opens it through " + game.source + ".")}</p>
          ${page.shots?.length > 0 && html`
            <div class="gameshelf-shots" role="group" aria-label=${t("gameshelf.screenshots")}>
              ${page.shots.map((src) => html`
                <img key=${src} src=${src} alt="" loading="eager" decoding="async" referrerpolicy="no-referrer" onError=${(e) => e.currentTarget.style.display = "none"} />`)}
            </div>`}
          ${ach?.list.length > 0 && html`<${Achievements} a=${ach} />`}
        </div>
      </div>
    </div>`;
}

function scaledGrid(fit, scale, shelf, el, names) {
  if (scale === 1) return fit;
  // Start from DashHub's normal column width, including its 10px gaps.
  const columns = fit?.gridTemplateColumns?.match(/^repeat\((\d+),\s*(?:(\d+)px|minmax)/);
  const count = Number(columns?.[1]);
  const width = Number(columns?.[2]) || parseFloat(fit?.gridAutoColumns) || 120;
  if (shelf) {
    const height = Math.max(1, (el?.clientHeight || 220) - 20);
    const extra = names ? 36 : 0;
    const size = Math.max(1, Math.min(Math.round(width * scale), Math.floor((height - extra) / 1.5)));
    const rows = Math.max(1, Math.floor((height + 10) / (size * 1.5 + extra + 10)));
    return {
      gridAutoFlow: "column", gridTemplateColumns: "none", gridTemplateRows: `repeat(${rows}, auto)`,
      gridAutoColumns: `${size}px`, justifyContent: "start", alignContent: "center",
      overflowX: "auto", overflowY: "hidden", touchAction: "pan-x"
    };
  }
  const target = count && !columns[2]
    ? `calc(${100 * scale / count}% - ${10 * (count - 1) * scale / count}px)`
    : `${Math.round(width * scale)}px`;
  return {
    gridTemplateColumns: `repeat(auto-fill, min(100%, ${target}))`,
    justifyContent: "center", alignContent: "start", overflowX: "hidden", overflowY: "auto", touchAction: "pan-y"
  };
}

function Library({ w }) {
  const s = gameshelf();
  const picked = new Set((w.games ?? []).map((g) => String(g.value ?? g)));
  const order = new Map([...picked].map((id,i) => [id,i]));
  const games = (state.value.gameshelf_library ?? []).filter((g) => (!picked.size || picked.has(String(g.id))) && (!w.source || w.source === "All" || w.source === g.source))
    .sort((a,b) => {
      const mode = w.sort || "recent";
      if (mode === "manual" && picked.size) return order.get(String(a.id)) - order.get(String(b.id));
      const diff = mode === "recent" ? (b.last || 0) - (a.last || 0) : mode === "size" ? (b.size || 0) - (a.size || 0) : 0;
      return diff || a.name.localeCompare(b.name, locale(), {numeric:true});
    }).slice(0, Math.max(1, Number(w.count) || 100));
  const scale = Math.min(250, Math.max(75, Number(w.coverScale) || 100)) / 100;
  const shelf = w.layout === "shelf";
  const [grid, plan] = (useCoverGrid ?? (() => [null, {}]))(games.length, { ratio: 1.5, min: 72, ideal: 120, scroll: shelf ? "horizontal" : "vertical", cover: ".gameshelf-cover" });
  const fit = scaledGrid(plan, scale, shelf, grid?.current, w.names);
  hooks.useLayoutEffect(() => {
    if (shelf && scale !== 1) grid?.current?.setAttribute("data-noswipe", "");
  });
  if (!s) return html`<${Empty} icon="gamepad" title=${t("gameshelf.steam_is_off")} hint=${t("gameshelf.turn_it_on_in_extensions")} />`;
  if (!s.found) return html`<${Empty} icon="gamepad" title=${t("gameshelf.no_steam_here")} hint=${t("gameshelf.see_extensions")} />`;
  if (!games.length) return html`<${Empty} icon="gamepad" title=${t("gameshelf.no_games_installed")} />`;
  const tap = (g) => {
    if (editing.value || w.tap === "none") return;
    if (w.tap === "launch") launch(w, g);
    else openSheet(GameSheet, { w, id: g.id });
  };
  return html`
    <div class=${`gameshelf-grid${w.names ? " names" : ""}`} ref=${grid} style=${fit} role="group" aria-label=${t("gameshelf.library")}>
      ${games.map((g) => html`
        <button key=${g.id} class=${`gameshelf-card${s.running_id === g.id ? " on" : ""}`} aria-label=${g.name}
          aria-disabled=${w.tap === "none"} onClick=${() => tap(g)}>
          <${Cover} game=${g} />
          ${g.state !== "ready" && html`
            <span class="gameshelf-badge" title=${t(`gameshelf.game_${g.state}`)}><${Icon} name="download" size=${14} /></span>
            ${g.progress != null && html`<span class="gameshelf-bar"><i style=${{ width: `${g.progress * 100}%` }} /></span>`}`}
          ${w.names && html`<span class="gameshelf-card-name" data-fit="0.8">${g.name}</span>`}
        </button>`)}
    </div>`;
}

registerWidget("gameshelf.library", Library);
