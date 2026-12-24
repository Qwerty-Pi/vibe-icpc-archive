"use strict";

const $ = (id) => document.getElementById(id);
const filters = ["coverage-year", "coverage-tier", "coverage-area", "coverage-pdf", "coverage-search", "coverage-gaps"];
let coverage;
let loaded = false;
let progressSignature;
let refreshing = false;
const statementCoverage = new Map();
const statementObserver = new IntersectionObserver((entries) => {
  for (const entry of entries) {
    if (!entry.isIntersecting) continue;
    statementObserver.unobserve(entry.target);
    showStatementCoverage(entry.target);
  }
});

function tag(name, value) {
  const part = document.createElement(name);
  if (value !== undefined) part.textContent = value;
  return part;
}

function link(label, url) {
  const item = tag("a", label);
  item.href = url;
  if (url.startsWith("http")) {
    item.target = "_blank";
    item.rel = "noopener";
  }
  return item;
}

async function request(path) {
  const url = path.startsWith("/") ? path : "/admin/api/" + path;
  const response = await fetch(url, {cache: "no-store"});
  if (response.status === 401) location.assign("/admin/login");
  if (!response.ok) throw new Error("Could not load coverage.");
  return response.json();
}

function updateLog(progress) {
  const sources = [
    ["Import", progress.events],
    ["Mirror", progress.mirror?.events],
    ["Backup", progress.private_backup?.events]
  ];
  const events = sources.flatMap(([source, records]) =>
    (records || []).map((record) => ({...record, source}))
  );
  events.sort((left, right) => Date.parse(right.at) - Date.parse(left.at));
  $("log-status").textContent = events.length ? "" : "No activity recorded yet.";
  $("activity-log").replaceChildren(...events.map((event) => {
    const row = tag("li");
    const time = tag("time", new Date(event.at).toLocaleString());
    time.dateTime = event.at;
    const message = event.message.replace(/\bprivately\b/gi, "locally").replace(/\bprivate\s+/gi, "");
    row.append(time, tag("span", `${event.source} · ${message}`));
    return row;
  }));
}

function chooseOptions(control, labels, first, before) {
  const options = labels.map((value) => new Option(coverage?.level_labels?.[value] || value, value));
  if (first) options.unshift(new Option(first, ""));
  control.replaceChildren(...options);
  if (before !== undefined && (before === "" || labels.map(String).includes(before))) control.value = before;
}

async function showStatementCoverage(cell) {
  const url = cell.dataset.coverageUrl;
  if (!statementCoverage.has(url)) statementCoverage.set(url, request(url));
  try {
    const status = await statementCoverage.get(url);
    if (!status.total) {
      cell.textContent = "No indexed problems";
      return;
    }
    const details = tag("details");
    const list = tag("ul");
    list.className = "coverage-statement-list";
    for (const problem of status.problems) {
      const row = tag("li");
      row.append(link("Problem " + problem.label, problem.url),
        document.createTextNode(problem.finished_statement ? " · Finished" : " · Unfinished"));
      list.append(row);
    }
    details.append(tag("summary", `${status.finished}/${status.total} finished`), list);
    cell.replaceChildren(details);
  } catch {
    statementCoverage.delete(url);
    const retry = tag("button", "Retry HTML status");
    retry.type = "button";
    retry.className = "button secondary";
    retry.addEventListener("click", () => showStatementCoverage(cell));
    cell.replaceChildren(retry);
  }
}

function render() {
  if (!coverage) return;
  const year = $("coverage-year").value;
  const tier = $("coverage-tier").value;
  const status = $("coverage-pdf").value;
  const area = $("coverage-area").value;
  const query = $("coverage-search").value.trim().toLowerCase();
  const rows = coverage.rows.filter((row) =>
    (!year || String(row.year || "") === year) &&
    (!tier || row.region === tier) &&
    (!area || regionName(row) === area) &&
    (!status || (status === "Saved statement" ? row.private_copy : status === "Saved tutorial" ? row.tutorial_pdf : row.pdf_status === status)) &&
    (!query || [row.title, row.id, row.area].some((value) => (value || "").toLowerCase().includes(query)))
  );
  if (year && !status && $("coverage-gaps").checked) {
    for (const series of coverage.series) {
      if (series.first >= Number(year) || series.last <= Number(year) || series.years.includes(Number(year))) continue;
      if (tier && series.region !== tier) continue;
      if (area && regionName(series) !== area) continue;
      if (query && ![series.title, series.id, series.area].some((value) => (value || "").toLowerCase().includes(query))) continue;
      rows.push({...series, year, existence: "No edition recorded", pdf_status: "—"});
    }
  }
  $("coverage-total").textContent = `${coverage.rows.length.toLocaleString()} editions`;
  const summary = coverage.summary.pdf;
  $("table-summary").textContent = `${rows.length} shown · ${coverage.private_count || 0} saved statements · ${coverage.tutorial_count || 0} tutorials · ${summary["Hosted PDF"] || 0} hosted · ${summary["External PDF"] || 0} external · ${summary["PDF not found"] || 0} without a known PDF · ${summary["Source unavailable"] || 0} with unavailable sources`;
  const table = $("coverage-rows");
  statementObserver.disconnect();
  if (!rows.length) {
    const empty = tag("td", "No contests match these filters.");
    empty.colSpan = 6;
    const row = tag("tr");
    row.append(empty);
    table.replaceChildren(row);
    return;
  }
  table.replaceChildren(...rows.map((item) => {
    const row = tag("tr");
    const title = tag("th");
    title.scope = "row";
    title.append(item.source ? link(item.title, item.source) : tag("span", item.title), tag("small", item.id));
    const pdf = tag("td");
    const url = item.local_id ? `/api/contests/${encodeURIComponent(item.local_id)}/pdf` : item.pdf_url;
    pdf.append(url ? link(item.pdf_status, url) : tag("span", item.pdf_status));
    if (item.private_copy) pdf.append(tag("br"), link("Download statement", `/admin/statements/${encodeURIComponent(item.statement_id || item.id)}?download=1`));
    if (item.tutorial_pdf) pdf.append(tag("br"), link("Download tutorial", `/admin/tutorials/${encodeURIComponent(item.tutorial_id || item.id)}`));
    if (!url && item.problem_source) pdf.append(tag("br"), link("Other problem source", item.problem_source));
    const existence = tag("td", item.existence);
    if (item.unconfirmed_details?.length) existence.append(tag("small", "Unconfirmed: " + item.unconfirmed_details.join(", ")));
    const html = tag("td", item.html_coverage_url ? "Loading…" : "—");
    if (item.html_coverage_url) html.dataset.coverageUrl = item.html_coverage_url;
    row.append(title, tag("td", coverage.level_labels[item.region] || "Practice"), tag("td", item.area || "—"), existence, pdf, html);
    return row;
  }));
  for (const cell of table.querySelectorAll("[data-coverage-url]")) statementObserver.observe(cell);
}

function regionName(row) {
  return row.area || "Unassigned";
}

function cellStatus({expected, found, pending}) {
  if (!expected) return ["?", "uncertain", "No documented edition"];
  if (found === expected) return ["✓", "complete", "All PDFs found"];
  if (!found && !pending) return ["×", "missing", "No PDFs found"];
  return ["?", "uncertain", pending ? "Checking PDFs" : "Partial PDF coverage"];
}

function renderMatrix() {
  if (!coverage) return;
  const tier = $("matrix-tier").value;
  const countsByYear = new Map();
  for (const row of coverage.rows) {
    if (!row.year || row.existence === "Upcoming" || (tier && row.region !== tier) || (row.subset_of && !row.local_id)) continue;
    const key = row.year + "/" + regionName(row);
    const counts = countsByYear.get(key) || {expected: 0, found: 0, pending: 0};
    counts.expected++;
    if (row.private_copy || row.pdf_status === "Hosted PDF" || row.pdf_status === "External PDF") counts.found++;
    if (row.pdf_status === "Checking sources") counts.pending++;
    countsByYear.set(key, counts);
  }
  const heading = tag("tr");
  for (const label of ["Year", ...coverage.areas]) {
    const cell = tag("th", label);
    cell.scope = "col";
    heading.append(cell);
  }
  $("matrix-header").replaceChildren(heading);
  const defaultCounts = {expected: 0, found: 0, pending: 0};
  const rows = coverage.years.map((year) => {
    const row = tag("tr");
    const heading = tag("th", year);
    heading.scope = "row";
    row.append(heading);
    for (const area of coverage.areas) {
      const counts = countsByYear.get(year + "/" + area) || defaultCounts;
      const [symbol, status, description] = cellStatus(counts);
      const cell = tag("td");
      const item = tag("button");
      item.type = "button";
      item.className = "matrix-cell matrix-" + status;
      item.title = `${area}, ${year}
${description} (${counts.found}/${counts.expected})`;
      item.setAttribute("aria-label", `${area}, ${year}. ${description}. ${counts.found} of ${counts.expected} PDFs.`);
      const mark = tag("strong", symbol);
      mark.setAttribute("aria-hidden", "true");
      item.append(mark, tag("span", counts.expected ? `${counts.found}/${counts.expected}` : "—"));
      item.addEventListener("click", () => {
        $("coverage-year").value = year;
        $("coverage-tier").value = tier;
        $("coverage-area").value = area;
        $("coverage-pdf").value = "";
        $("coverage-search").value = "";
        render();
        $("edition-details").scrollIntoView({block: "start"});
        $("coverage-year").focus({preventScroll: true});
      });
      cell.append(item);
      row.append(cell);
    }
    return row;
  });
  $("matrix-rows").replaceChildren(...rows);
}

async function refresh() {
  if (refreshing) return;
  refreshing = true;
  try {
    const progress = await request("coverage/progress");
    const signature = [progress.updated_at, progress.state, progress.processed, progress.mirror?.updated_at, progress.private_backup?.updated_at].join("/");
    if (!loaded || signature !== progressSignature) {
      updateLog(progress);
      coverage = await request("coverage");
      statementCoverage.clear();
      const year = $("coverage-year");
      if (coverage.years.length) {
        const latest = coverage.rows.find((row) => row.year && row.existence === "Documented");
        chooseOptions(year, coverage.years, "All years", year.options.length ? year.value : String(latest?.year || coverage.years[0]));
      }
      chooseOptions($("coverage-tier"), coverage.tiers, "All levels", $("coverage-tier").value);
      chooseOptions($("matrix-tier"), coverage.tiers, "All levels", $("matrix-tier").value);
      chooseOptions($("coverage-area"), coverage.areas, "All regions", $("coverage-area").value);
      renderMatrix();
      loaded = true;
      progressSignature = signature;
      render();
    }
  } catch (error) {
    $("log-status").textContent = error.message + " Retrying…";
  } finally {
    refreshing = false;
  }
}

filters.forEach((id) => $(id).addEventListener(id === "coverage-search" ? "input" : "change", render));
$("matrix-tier").addEventListener("change", renderMatrix);
window.addEventListener("focus", () => {
  statementCoverage.clear();
  render();
});
refresh();
setInterval(refresh, 4000);
