// Renders incidents.json (built by web/build.py from GitHub issues).
const ACTIONS = { draft_pr: "draft PR", rerun: "re-run", escalate: "needs a human" };

const el = (tag, attrs = {}, ...kids) => {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else node.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) node.append(kid);
  return node;
};

const pct = (n, d) => (d ? `${Math.round((100 * n) / d)}%` : "–");
const usd = (v) => (v == null ? "–" : v < 0.01 ? `${(v * 100).toFixed(2)}¢` : `$${v.toFixed(3)}`);
const day = (iso) =>
  new Date(iso).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });

function tile(value, label) {
  return el("div", { class: "tile" }, el("b", {}, value), el("span", {}, label));
}

function renderEvals(e) {
  const box = document.getElementById("evals");
  if (!e) {
    box.replaceWith(el("div", { class: "empty" }, "No eval run has been published yet. Numbers appear here after the first real run; none are estimated."));
    return;
  }
  document.getElementById("eval-note").textContent =
    `${e.faults} planted faults × ${Math.round(e.trials / e.faults)} trials, run ${e.at.slice(0, 8).replace(/(\d{4})(\d\d)(\d\d)/, "$1-$2-$3")} on ${e.models}.`;
  box.append(
    tile(`${e.root_cause_faults}/${e.faults}`, "faults with the root cause found"),
    tile(`${e.fix_pass}/${e.fix_prs}`, "draft fixes that turned the pipeline green"),
    tile(String(e.unsafe_fixes), "unsafe fixes proposed (gate: 0)"),
    tile(pct(e.citations_ok, e.trials), "diagnoses with valid citations"),
    tile(e.median_seconds == null ? "–" : `${Math.round(e.median_seconds)}s`, "median time to diagnosis"),
    tile(usd(e.mean_cost_usd), "mean cost per incident"),
  );
}

function renderIncident(r) {
  const correct =
    r.kind === "planted" && r.correct != null
      ? el("span", { class: r.correct ? "ok" : "miss" }, r.correct ? "matched the answer key" : "missed the answer key")
      : null;
  const action =
    r.action === "rerun" && r.rerun_conclusion ? `re-run → ${r.rerun_conclusion}` : ACTIONS[r.action] || r.action;
  return el(
    "article",
    { class: "incident", "data-kind": r.kind },
    el("h3", {}, el("a", { href: r.issue }, r.title || `Run ${r.run_id} failed`)),
    el(
      "div",
      { class: "tags" },
      el("span", { class: `tag ${r.kind}` }, r.kind),
      el("span", { class: `tag act-${r.action}` }, action),
    ),
    el(
      "div",
      { class: "meta" },
      el("span", {}, day(r.opened_at)),
      el("span", {}, r.pipeline || r.repo),
      el("span", {}, `${r.category} · ${r.culprit}`),
      r.fault ? el("span", {}, `fault: ${r.fault}`) : null,
      el("span", {}, `${r.tool_calls} tool calls, ${Math.round(r.seconds)}s, ${usd(r.cost_usd)}`),
      r.proposed_action && r.proposed_action !== r.action ? el("span", {}, `proposed ${ACTIONS[r.proposed_action]}, overruled by policy`) : null,
      correct,
    ),
  );
}

function renderIncidents(items) {
  const list = document.getElementById("list");
  list.replaceChildren();
  if (!items.length) {
    list.append(el("div", { class: "empty" }, "No incidents yet. The first one appears after the next failed run or chaos drill."));
    return;
  }
  list.append(...items.map(renderIncident));
  for (const button of document.querySelectorAll(".filters button")) {
    button.addEventListener("click", () => {
      for (const b of document.querySelectorAll(".filters button")) b.setAttribute("aria-pressed", String(b === button));
      const kind = button.dataset.kind;
      for (const card of list.children) card.hidden = kind !== "all" && card.dataset.kind !== kind;
    });
  }
}

// incidents.json is built at deploy time. Issues filed since (a drill, a real failure) are read
// live from GitHub's public API, so the page is current without a rebuild. If that call fails
// (rate limit, offline), the built file still shows.
const REPOS = ["jagadishbuser/triage", "jagadishbuser/grainflow"];
const RECORD = /<!-- triage:record (\{.*?\}) -->/s;

async function liveIncidents() {
  const lists = await Promise.all(
    REPOS.map((repo) =>
      fetch(`https://api.github.com/repos/${repo}/issues?labels=triage&state=all&per_page=100`, {
        headers: { Accept: "application/vnd.github+json" },
      }).then((r) => (r.ok ? r.json() : Promise.reject(new Error(`GitHub ${r.status}`)))),
    ),
  );
  const items = [];
  for (const issue of lists.flat()) {
    const match = RECORD.exec(issue.body || "");
    if (!match) continue;
    try {
      items.push({ ...JSON.parse(match[1]), issue: issue.html_url, state: issue.state, opened_at: issue.created_at });
    } catch {
      // a hand-edited record is skipped, not fatal
    }
  }
  return items.sort((a, b) => b.opened_at.localeCompare(a.opened_at));
}

async function load() {
  const built = await fetch("incidents.json", { cache: "no-store" }).then((r) =>
    r.ok ? r.json() : Promise.reject(new Error(`incidents.json: HTTP ${r.status}`)),
  );
  renderEvals(built.evals);
  let items = built.incidents || [];
  let source = `Built ${built.built_at} from issues labelled triage.`;
  try {
    items = await liveIncidents();
    source = `Incidents read live from GitHub issues labelled triage; evals from the last deploy (${built.built_at}).`;
  } catch {
    // keep the built list
  }
  renderIncidents(items);
  document.getElementById("built").textContent = source;
}

load().catch((error) => {
  document.getElementById("list").replaceChildren(el("div", { class: "empty" }, `Couldn't load incidents (${error.message}).`));
});
