"use strict";

const $ = (id) => document.getElementById(id);
const filters = ["coverage-year", "coverage-tier", "coverage-pdf", "coverage-search", "coverage-gaps"];
const state = $("run-state");
const bar = $("progress-bar");
let coverage;
let loaded = false;
let progressSignature;
let refreshing = false;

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
  const response = await fetch("/admin/api/" + path, {cache: "no-store"});
  if (response.status === 401) location.assign("/admin/login");
  if (!response.ok) throw new Error("Could not load coverage.");
  return response.json();
}

function updateProgress(progress) {
  state.textContent = progress.state || "Not started";
  $("progress-summary").textContent = progress.total
    ? `${progress.processed} of ${progress.total} contest records processed · ${progress.linked} external PDFs verified · ${progress.checked} PDF URLs checked`
    : "Import events will appear here when a run starts.";
  bar.hidden = !progress.total;
  if (progress.total) {
    bar.max = progress.total;
    bar.value = progress.processed;
  }
  const events = (progress.events || []).slice().reverse().map((event) => {
    const row = tag("li");
    const time = tag("time", new Date(event.at).toLocaleTimeString());
    time.dateTime = event.at;
    row.append(time, tag("span", event.message));
    return row;
  });
  $("progress-log").replaceChildren(...events);
}

function chooseOptions(control, labels, first, before) {
  const options = labels.map((value) => new Option(value, value));
  if (first) options.unshift(new Option(first, ""));
  control.replaceChildren(...options);
  if (before !== undefined && (before === "" || labels.map(String).includes(before))) control.value = before;
}

function render() {
  if (!coverage) return;
  const year = $("coverage-year").value;
  const tier = $("coverage-tier").value;
  const status = $("coverage-pdf").value;
  const query = $("coverage-search").value.trim().toLowerCase();
  const rows = coverage.rows.filter((row) =>
    (!year || String(row.year || "") === year) &&
    (!tier || row.region === tier) &&
    (!status || row.pdf_status === status) &&
    (!query || [row.title, row.id, row.area].some((value) => (value || "").toLowerCase().includes(query)))
  );
  if (year && !status && $("coverage-gaps").checked) {
    for (const series of coverage.series) {
      if (series.first >= Number(year) || series.last <= Number(year) || series.years.includes(Number(year))) continue;
      if (tier && series.region !== tier) continue;
      if (query && ![series.title, series.id, series.area].some((value) => (value || "").toLowerCase().includes(query))) continue;
      rows.push({...series, year, existence: "No edition recorded", pdf_status: "—"});
    }
  }
  $("coverage-total").textContent = `${coverage.rows.length.toLocaleString()} editions`;
  const summary = coverage.summary.pdf;
  $("table-summary").textContent = `${rows.length} shown · ${summary["Hosted PDF"] || 0} hosted · ${summary["External PDF"] || 0} external · ${summary["PDF not found"] || 0} without a known PDF · ${summary["Source unavailable"] || 0} with unavailable sources`;
  const table = $("coverage-rows");
  if (!rows.length) {
    const empty = tag("td", "No contests match these filters.");
    empty.colSpan = 5;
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
    if (!url && item.problem_source) pdf.append(tag("br"), link("Other problem source", item.problem_source));
    const existence = tag("td", item.existence);
    if (item.unconfirmed_details?.length) existence.append(tag("small", "Unconfirmed: " + item.unconfirmed_details.join(", ")));
    row.append(title, tag("td", item.region || "—"), tag("td", item.area || "—"), existence, pdf);
    return row;
  }));
}

async function refresh() {
  if (refreshing) return;
  refreshing = true;
  try {
    const progress = await request("coverage/progress");
    const signature = [progress.updated_at, progress.state, progress.processed].join("/");
    if (!loaded || signature !== progressSignature) {
      updateProgress(progress);
      coverage = await request("coverage");
      const year = $("coverage-year");
      if (coverage.years.length) {
        const latest = coverage.rows.find((row) => row.year && row.existence === "Documented");
        chooseOptions(year, coverage.years, "All years", year.options.length ? year.value : String(latest?.year || coverage.years[0]));
      }
      chooseOptions($("coverage-tier"), coverage.tiers, "All tiers", $("coverage-tier").value);
      loaded = true;
      progressSignature = signature;
      render();
    }
  } catch (error) {
    $("progress-summary").textContent = error.message + " Retrying…";
  } finally {
    refreshing = false;
  }
}

filters.forEach((id) => $(id).addEventListener(id === "coverage-search" ? "input" : "change", render));
refresh();
setInterval(refresh, 4000);
