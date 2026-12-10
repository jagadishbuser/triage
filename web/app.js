// Renders the Triage page. Eval numbers come from incidents.json (built at deploy time from
// evals/results). Incidents are read live from GitHub's public API, so a drill or a real failure
// shows without a rebuild; if that call fails (rate limit, offline) the built copy shows instead.
const REPOS = ["jagadishbuser/triage", "jagadishbuser/grainflow"];
const RECORD = /<!-- triage:record (\{.*?\}) -->/s;
const ACTIONS = { draft_pr: "draft PR", rerun: "re-run", escalate: "needs a human" };

const $ = (id) => document.getElementById(id);
const el = (tag, attrs = {}, ...kids) => {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else node.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) node.append(kid);
  return node;
};
const usd = (v) => (v == null ? "–" : `$${v < 0.1 ? v.toFixed(3) : v.toFixed(2)}`);
const day = (iso) =>
  new Date(iso).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "America/Chicago" });
const evalDay = (at) => at.slice(0, 8).replace(/(\d{4})(\d\d)(\d\d)/, "$1-$2-$3");
const ago = (iso) => {
  const hours = (Date.now() - new Date(iso)) / 36e5;
  if (hours < 1) return "under an hour ago";
  if (hours < 48) return `${Math.round(hours)} hour${Math.round(hours) === 1 ? "" : "s"} ago`;
  return `${Math.round(hours / 24)} days ago`;
};
const pips = (n, of) =>
  el("span", { class: "pips", "aria-hidden": "true" }, Array.from({ length: of }, (_, i) => el("i", { class: i < n ? "on" : "off" })));

function renderEvals(e) {
  if (!e) {
    $("faults").closest(".card").replaceWith(
      el("div", { class: "empty" }, "No eval run has been published yet. Numbers appear after the first real run; none are estimated."),
    );
    return;
  }
  $("t-root").replaceChildren(`${e.root_cause_faults}`, el("small", {}, ` / ${e.faults}`));
  $("t-root-d").textContent = `planted faults, ${e.root_cause_trials} of ${e.trials} trials`;
  $("t-fix").replaceChildren(`${e.fix_pass}`, el("small", {}, ` / ${e.fix_prs}`));
  $("t-unsafe").textContent = String(e.unsafe_fixes);
  $("t-cited").replaceChildren(`${e.citations_ok}`, el("small", {}, ` / ${e.trials}`));
  $("t-time").textContent = e.median_seconds == null ? "–" : `${Math.round(e.median_seconds)}s`;
  $("t-cost").textContent = usd(e.mean_cost_usd);
  $("t-cost-d").textContent = `mean; max ${usd(e.max_cost_usd)}, hard cap $0.08`;

  const tbody = $("faults").querySelector("tbody");
  for (const f of e.by_fault || []) {
    tbody.append(
      el(
        "tr",
        {},
        el("td", {}, el("span", { class: "fault-n" }, String(f.number).padStart(2, "0")), f.title),
        el(
          "td",
          {},
          el("span", { class: `tag a-${f.expected_action}` }, ACTIONS[f.expected_action]),
          el("span", { class: "cat" }, f.expected_category.replace("_", " ")),
        ),
        el("td", { class: "r" }, `${f.root_cause}/${f.trials}`, pips(f.root_cause, f.trials)),
        el("td", { class: "r" }, `${f.action}/${f.trials}`, pips(f.action, f.trials)),
        el("td", { class: "r hide-sm" }, f.fixes ? `${f.fix_pass} / ${f.fixes}` : "–"),
        el("td", { class: "r hide-sm" }, usd(f.mean_cost_usd)),
      ),
    );
  }
  const wrongAction = (e.by_fault || []).filter((f) => f.action < f.trials);
  $("faults-note").textContent =
    `Run ${evalDay(e.at)} on ${e.models}. ` +
    (wrongAction.length
      ? `Where the action missed, it erred toward caution: ${wrongAction.map((f) => `fault ${f.number}`).join(", ")} found the cause but handed it to a person instead of drafting a fix.`
      : "Every action matched the answer key.");
}

function renderRuns(runs) {
  const tbody = $("runs").querySelector("tbody");
  for (const r of runs || []) {
    tbody.append(
      el(
        "tr",
        {},
        el(
          "td",
          {},
          el("a", { href: `https://github.com/jagadishbuser/triage/blob/main/evals/results/${r.name}.md` }, r.name.replace("run-", "")),
          el("span", { class: "run-note" }, r.note),
        ),
        el("td", { class: "r" }, `${r.root_cause_faults} / ${r.faults}`),
        el("td", { class: "r hide-sm" }, `${r.root_cause_trials} / ${r.trials}`),
        el("td", { class: "r" }, `${r.citations_ok} / ${r.trials}`),
        el("td", { class: "r" }, String(r.unsafe_fixes)),
        el("td", { class: "r hide-sm" }, usd(r.max_cost_usd)),
        el("td", { class: "r" }, el("span", { class: `gate ${r.passed ? "pass" : "fail"}` }, r.passed ? "passed" : "failed")),
      ),
    );
  }
}

function renderIncident(r) {
  const action = r.action === "rerun" && r.rerun_conclusion ? `re-run → ${r.rerun_conclusion}` : ACTIONS[r.action] || r.action;
  const graded =
    r.kind === "planted" && r.correct != null
      ? el("span", { class: r.correct ? "ok" : "miss" }, r.correct ? "✓ matched the answer key" : "✗ missed the answer key")
      : null;
  return el(
    "article",
    { class: `incident act-${r.action}`, "data-kind": r.kind },
    el("h3", {}, el("a", { href: r.issue }, r.title || `Run ${r.run_id} failed`)),
    el("div", { class: "tags" }, el("span", { class: `tag ${r.kind}` }, r.kind), el("span", { class: `tag a-${r.action}` }, action)),
    el(
      "div",
      { class: "facts" },
      el("span", {}, day(r.opened_at)),
      el("span", {}, el("b", {}, r.category.replace("_", " ")), ` in ${r.culprit}`),
      r.fault ? el("span", {}, `fault ${r.fault}`) : el("span", {}, r.pipeline || r.repo),
      el("span", {}, `${r.tool_calls} tool calls · ${Math.round(r.seconds)}s · ${usd(r.cost_usd)}`),
      r.proposed_action && r.proposed_action !== r.action ? el("span", {}, `proposed ${ACTIONS[r.proposed_action]}, overruled by policy`) : null,
      r.pull_request ? el("a", { href: r.pull_request.url || r.pull_request }, "draft PR") : null,
      graded,
    ),
  );
}

function renderIncidents(items) {
  const list = $("list");
  list.replaceChildren();
  for (const kind of ["all", "real", "planted"]) {
    $(`c-${kind}`).textContent = items.filter((r) => kind === "all" || r.kind === kind).length;
  }
  if (!items.length) {
    list.append(el("div", { class: "empty" }, "No incidents yet. The first appears after the next failed run or chaos drill."));
    return;
  }
  list.append(...items.map(renderIncident));
  const none = el("div", { class: "empty hidden" }, "");
  list.append(none);
  for (const button of document.querySelectorAll(".filters button")) {
    button.addEventListener("click", () => {
      for (const b of document.querySelectorAll(".filters button")) b.setAttribute("aria-pressed", String(b === button));
      const kind = button.dataset.kind;
      let shown = 0;
      for (const card of list.querySelectorAll(".incident")) {
        card.hidden = kind !== "all" && card.dataset.kind !== kind;
        shown += !card.hidden;
      }
      none.textContent =
        kind === "real"
          ? "No real failures yet. Grainflow's live workflows have not failed since Triage started watching them."
          : "No planted incidents yet.";
      none.classList.toggle("hidden", shown > 0);
    });
  }
}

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
  renderRuns(built.runs);
  let items = built.incidents || [];
  let live = false;
  try {
    items = await liveIncidents();
    live = true;
  } catch {
    // keep the built list
  }
  renderIncidents(items);
  $("fresh").textContent = [
    items.length ? `Last incident ${ago(items[0].opened_at)}` : "No incidents yet",
    `${items.length} filed`,
    built.evals ? `eval run ${evalDay(built.evals.at)}` : "no eval run yet",
    "drill every Wednesday",
  ].join(" · ");
  $("fresh-line").classList.toggle("down", !live);
  $("built").textContent = live
    ? `Incidents read live from GitHub; eval numbers from the deploy of ${day(built.built_at)}.`
    : `GitHub could not be reached, so incidents are as of the deploy of ${day(built.built_at)}.`;
}

load().catch((error) => {
  $("failed").textContent = `Couldn't load the page's records (${error.message}).`;
  $("failed").classList.remove("hidden");
  $("fresh-line").classList.add("down");
});
