"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const contestRows = $("#contest-rows");
const modal = $("#modal");
const form = $("#modal-form");
const body = $("#modal-body");
const actions = $("#modal-actions");
const error = $("#modal-error");
const search = $("#search");
const year = $("#year");
const region = $("#region");
const area = $("#area");
const status = $("#archive-status");
const canManage = document.body.dataset.canManage === "true";
const imageDir = "/static/";
let contests = [];
let page = 1;
const pageSize = 30;
let dialogVersion = 0;
let toastTimer;
let deepLinkOpen = false;

function element(tag, className, label) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (label !== undefined) item.textContent = label;
  return item;
}

function button(label, className, action) {
  const item = element("button", className, label);
  item.type = "button";
  if (action) item.addEventListener("click", action);
  return item;
}

function link(label, className, href) {
  const item = element("a", className, label);
  item.href = href;
  return item;
}

function image(className, src) {
    const item = element("img", className);
    item.src = imageDir + src;
    return item;
}

/*
    levels classification of contests.
    we treat everything below subregional
    as practice contest.
*/
const LevelLabels = {
    "world-finals": "World Finals",
    "regional-finals": "Regional Finals",
    "regional": "Regional",
    "subregional": "Subregional",
    "practice": "Practice"
};

function levelBadge(level) {
    if (!Object.hasOwn(LevelLabels, level)) {
        level = "practice";
    }
    const badge = element("div", "level-badge");
    const icon = image("level-icon", `level-icon-${level}.svg`);
    const label = element("span", "level-text", LevelLabels[level]);
    badge.append(icon, label);
    return badge;
}

function hasStatement(contest) {
  return contest.filename || contest.statement_url || contest.pdf_url;
}

function pdfURL(contest) {
  return contest.statement_url || contest.pdf_url || "/api/contests/" + encodeURIComponent(contest.id) + "/pdf";
}

function pdfLink(contest, className) {
  const item = link("PDF ↗", className, pdfURL(contest));
  item.target = "_blank";
  item.rel = "noopener";
  return item;
}

async function api(path, options = {}, admin = false) {
  if (options.method) options.headers = {
    "X-Archive-Request": "1",
    "X-Archive-CSRF": $('meta[name="archive-csrf"]').content
  };
  const prefix = admin || options.method ? "/admin/api/" : "/api/";
  const response = await fetch(prefix + path, options);
  if (response.status === 401) location.assign("/admin/login");
  if (!response.ok) {
    const failure = await response.json().catch(() => ({}));
    throw new Error(failure.error || "The request failed. Please try again.");
  }
  return response.status === 204 ? null : response.json();
}

function notify(message) {
  const toast = $("#toast");
  toast.textContent = message;
  toast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toast.hidden = true; }, 4500);
}

function contestRow(contest) {
  const row = element("tr", "contest-row");
  const yearCell = element("td", "", contest.year || "—");
  const titleCell = element("td", "");
  const title = button(contest.title, "admin-title-button", () => showDetails(contest));
  titleCell.append(title);
  const idCell = element("td", "contest-id");
  idCell.append(element("span", "", contest.id));
  const levelCell = element("td");
  levelCell.append(levelBadge(contest.region));
  const areaCell = element("td", "", contest.area || "—");
  const pdfCell = element("td");
  if (hasStatement(contest)) pdfCell.append(pdfLink(contest, "pdf-link"));
  if (contest.tutorial_url) {
    if (pdfCell.childNodes.length) pdfCell.append(element("br"));
    pdfCell.append(link("Download tutorial", "pdf-link", contest.tutorial_url));
  }
  row.append(yearCell, idCell, titleCell, areaCell, levelCell, pdfCell);
  if (canManage) {
    const cell = element("td", "admin-actions");
    cell.append(contestMenu(contest));
    row.append(cell);
  }
  return row;
}

function contestMenu(contest) {
  const tools = element("details", "card-tools");
  const summary = element("summary", "icon-button", "⋯");
  summary.setAttribute("aria-label", "Actions for " + contest.title);
  summary.addEventListener("click", () => closeMenus(tools));
  const menu = element("div", "menu");
  const open = (action) => () => { tools.open = false; action(contest); };
  menu.append(button("Edit contest", "", open(editContest)));
  if (hasStatement(contest) && !contest.pdf_url) {
    menu.append(link("Download PDF", "", pdfURL(contest) + "?download=1"));
  }
  if (contest.filename && !contest.catalog_record) {
    menu.append(button("Delete contest", "danger", open(deleteContest)));
  }
  tools.append(summary, menu);
  return tools;
}

function closeMenus(except) {
  document.querySelectorAll(".card-tools[open]").forEach((item) => {
    if (item !== except) item.open = false;
  });
}

function render() {
  const query = search.value.trim().toLowerCase();
  const matches = contests.filter((contest) =>
    (!year.value || String(contest.year) === year.value) &&
    (!region.value || contest.region === region.value) &&
    (!area.value || contest.area === area.value) &&
    (!query || [contest.title, contest.id, contest.filename, contest.region, LevelLabels[contest.region], contest.area]
      .some((value) => (value || "").toLowerCase().includes(query)))
  );
  matches.sort((left, right) => {
    const alpha = left.title.localeCompare(right.title);
    if (!left.year || !right.year) return Number(Boolean(right.year)) - Number(Boolean(left.year)) || alpha;
    return right.year - left.year || alpha;
  });
  $("#collection-total").textContent = contests.length + (contests.length === 1 ? " contest" : " contests");
  const totalPages = Math.ceil(matches.length / pageSize);
  page = Math.max(1, Math.min(page, totalPages));
  const start = (page - 1) * pageSize;
  status.textContent = matches.length
    ? `Showing ${start + 1}–${Math.min(start + pageSize, matches.length)} of ${matches.length} problemsets`
    : "No problemsets to show";
  const visible = matches.slice(start, start + pageSize);
  contestRows.replaceChildren(...visible.map(contestRow));
  const pages = $("#catalog-pages");
  pages.hidden = totalPages <= 1;
  pages.replaceChildren();
  if (!pages.hidden) {
    const move = (direction) => () => {
      page += direction;
      render();
      $("#catalog-title").scrollIntoView({block: "start"});
      (pages.querySelector("button:not(:disabled)") || status).focus();
    };
    const previous = button("Previous", "button secondary", move(-1));
    previous.disabled = page === 1;
    const next = button("Next", "button secondary", move(1));
    next.disabled = page === totalPages;
    pages.append(previous, element("span", "", `Page ${page} of ${totalPages}`), next);
  }
  if (matches.length) return;
  if (canManage) {
    const row = element("tr", "archive-empty");
    const cell = element("td", "", "No matching problemsets.");
    cell.colSpan = canManage ? 7 : 6;
    row.append(cell);
    contestRows.replaceChildren(row);
  }
}

async function loadContests() {
  contests = await api("contests", {}, canManage);
  const previous = year.value;
  const years = [...new Set(contests.map((contest) => contest.year).filter(Boolean))].sort((a, b) => b - a);
  year.replaceChildren(new Option("All years", ""), ...years.map((value) => new Option(value)));
  if (years.includes(Number(previous))) year.value = previous;
  const previousArea = area.value;
  const areas = [...new Set(contests.map((contest) => contest.area).filter(Boolean))]
    .sort((left, right) => left.localeCompare(right));
  area.replaceChildren(new Option("All regions", ""), ...areas.map((value) => new Option(value, value)));
  if (areas.includes(previousArea)) area.value = previousArea;
  render();
}

function clearLink() {
  if (!deepLinkOpen) return;
  deepLinkOpen = false;
  const url = new URL(location.href);
  url.searchParams.delete("contest");
  history.replaceState(null, "", url);
}

function openDialog(title, description, submit) {
  const version = ++dialogVersion;
  $("#modal-title").textContent = title;
  $("#modal-description").textContent = description;
  body.replaceChildren();
  body.inert = false;
  actions.replaceChildren();
  error.hidden = true;
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (!submit) return;
    error.hidden = true;
    const submitButton = $('button[type="submit"]', actions);
    submitButton.disabled = true;
    body.inert = true;
    try {
      await submit();
    } catch (failure) {
      if (version === dialogVersion) showError(failure.message);
    } finally {
      submitButton.disabled = false;
      if (version === dialogVersion) body.inert = false;
    }
  };
  if (!modal.open) modal.showModal();
  return version;
}

function showError(message) {
  error.textContent = message;
  error.hidden = false;
  error.scrollIntoView({ block: "nearest" });
}

function closeDialog() {
  dialogVersion += 1;
  clearLink();
  modal.close();
}

function footerButtons(label) {
  const save = button(label, "button primary");
  save.type = "submit";
  actions.append(button("Cancel", "button secondary", closeDialog), save);
  return save;
}

function addFields(container, values) {
  const fields = $("#fields").content.firstElementChild.cloneNode(true);
  for (const name of ["title", "id", "year", "region"]) {
    $('[name="' + name + '"]', fields).value = values[name] ?? "";
  }
  container.append(fields);
  return fields;
}

function readFields(container) {
  return Object.fromEntries([...container.querySelectorAll("input,select")].map((input) => [input.name, input.value]));
}

function showDetails(contest) {
  openDialog(contest.title, contest.sample ? "Sample problemset" : contest.pdf_url && !contest.statement_url ? "Externally hosted PDF" : "Contest problemset");
  const url = new URL(location.href);
  url.searchParams.set("contest", contest.id);
  history.replaceState(null, "", url);
  deepLinkOpen = true;
  const list = element("dl", "details");
  for (const [name, value] of [
    ["Contest ID", contest.id], ["Year", contest.year || "Unspecified"],
    ["Contest level", LevelLabels[contest.region] || LevelLabels.practice], ["Super-region", contest.area],
    ["PDF", contest.filename], ["Pages", contest.pages]
  ]) {
    if (value) list.append(element("dt", "", name), element("dd", "", value));
  }
  if (contest.source_pdf_url) {
    const reference = element("dd");
    reference.append(link("Source PDF ↗", "pdf-link", contest.source_pdf_url));
    list.append(element("dt", "", "PDF source"), reference);
  }
  if (contest.source) {
    const reference = element("dd");
    reference.append(link("Contest record ↗", "pdf-link", contest.source));
    list.append(element("dt", "", "Catalogue"), reference);
  }
  if (contest.attribution) {
    const {credit, url, license, license_url: licenseURL, evidence_url: evidenceURL} = contest.attribution;
    const source = element("dd");
    source.append(link(credit, "pdf-link", url));
    const terms = element("dd");
    terms.append(link(license, "pdf-link", licenseURL), document.createTextNode(" · Unmodified PDF"));
    if (evidenceURL) terms.append(document.createTextNode(" · "), link("Publisher’s notice", "pdf-link", evidenceURL));
    list.append(element("dt", "", "Source"), source, element("dt", "", "License"), terms);
  }
  body.append(list);
  if (canManage) {
    actions.append(button("Edit contest", "button secondary", () => editContest(contest)));
  }
  if (contest.filename) actions.append(link("Download PDF", "button secondary", pdfURL(contest) + "?download=1"));
  if (hasStatement(contest)) actions.append(pdfLink(contest, "button primary"));
  if (contest.tutorial_url) actions.append(link("Download tutorial", "button secondary", contest.tutorial_url));
}

async function finishMutation(version, message) {
  if (version === dialogVersion) closeDialog();
  notify(message);
  try {
    await loadContests();
  } catch {
    status.textContent = "The change was saved. Reload the page to refresh the archive.";
  }
}

function editContest(contest) {
  const version = openDialog("Edit contest", "Update the contest details or replace its PDF.", async () => {
    const data = new FormData();
    for (const [name, value] of Object.entries(readFields(fields))) data.append(name, value);
    if (file.files.length) data.append("file", file.files[0]);
    await api("contests/" + encodeURIComponent(contest.id), { method: "PATCH", body: data });
    await finishMutation(version, "Contest updated.");
  });
  const fields = addFields(body, contest);
  $('[name="id"]', fields).readOnly = Boolean(contest.catalog_record);
  const areaField = element("label", "field", "Region");
  const regionInput = element("input");
  regionInput.name = "area";
  regionInput.maxLength = 120;
  regionInput.value = contest.area || "";
  areaField.append(regionInput);
  fields.append(areaField);
  const replace = element("label", "field", "Statement PDF (optional)");
  const file = element("input");
  file.type = "file";
  file.accept = ".pdf,application/pdf";
  replace.append(file);
  if (contest.filename) replace.append(element("small", "", "Current file: " + contest.filename));
  body.append(replace);
  footerButtons("Save changes");
}

function deleteContest(contest) {
  const version = openDialog("Delete contest?", "", async () => {
    await api("contests/" + encodeURIComponent(contest.id), { method: "DELETE" });
    await finishMutation(version, "Contest deleted.");
  });
  body.append(element("p", "", "Remove “" + contest.title + "” from the archive?"));
  footerButtons("Delete contest");
}

function uploadDialog(bulk, suggested) {
  let rows = [];
  let selecting = 0;
  const version = openDialog(bulk ? "Bulk upload" : "Add contest",
    bulk ? "Review inferred details for up to 30 PDFs before importing." : "Choose a PDF and review its inferred contest details.", async () => {
      const data = new FormData();
      const ready = rows.filter((row) => row.fields);
      for (const row of ready) data.append("files", row.file);
      data.append("records", JSON.stringify(ready.map((row) => readFields(row.fields))));
      const created = await api("contests", { method: "POST", body: data });
      await finishMutation(version, created.length === 1 ? "Contest added." : created.length + " contests added.");
    });

  const drop = element("label", "drop");
  const fileInput = element("input");
  fileInput.type = "file";
  fileInput.accept = ".pdf,application/pdf";
  fileInput.multiple = bulk;
  drop.append(element("strong", "", bulk ? "Drop PDFs here or choose files" : "Drop a PDF here or choose a file"),
    fileInput, element("p", "", "25 MB per PDF · 100 MB per upload"));
  const feedback = element("p", "", "");
  feedback.setAttribute("role", "status");
  feedback.hidden = true;
  const queue = element("div", "review-queue");
  body.append(drop, feedback, queue);
  const save = footerButtons(bulk ? "Import problemsets" : "Add contest");
  save.disabled = true;

  function updateSave() {
    save.disabled = !rows.some((row) => row.fields);
  }

  async function selectFiles(files) {
    if (!files.length) return;
    const selection = ++selecting;
    rows = [];
    queue.replaceChildren();
    save.disabled = true;
    error.hidden = true;
    feedback.hidden = true;
    if (files.length > (bulk ? 30 : 1)) {
      showError(bulk ? "Choose up to 30 PDF files." : "Choose one PDF, or use Bulk upload.");
      return;
    }
    const data = new FormData();
    for (const file of files) data.append("files", file);
    feedback.textContent = files.length === 1 ? "Reading PDF…" : "Reading PDFs…";
    feedback.hidden = false;
    try {
      const inferred = await api("inspect", { method: "POST", body: data });
      if (version !== dialogVersion || selection !== selecting) return;
      rows = inferred.map((record, index) => {
        const item = element("div", "review");
        const file = files[index];
        const row = { file };
        const header = element("div", "review-head");
        header.append(element("p", "", file.name),
          button("Remove", "button secondary", () => {
            rows = rows.filter((candidate) => candidate !== row);
            item.remove();
            if (!rows.length) fileInput.value = "";
            updateSave();
          }));
        item.append(header);
        if (record.error) item.append(element("p", "error", record.error));
        else {
          const suggestion = suggested ? "Title and ID from the contest catalogue" : "Title suggested from " + record.source;
          item.append(element("small", "", suggestion + " · " + record.pages + " page" + (record.pages === 1 ? "" : "s")));
          row.fields = addFields(item, suggested || record);
        }
        queue.append(item);
        return row;
      });
      updateSave();
    } catch (failure) {
      if (version === dialogVersion && selection === selecting) showError(failure.message);
    } finally {
      if (version === dialogVersion && selection === selecting) feedback.hidden = true;
    }
  }

  fileInput.addEventListener("change", () => selectFiles([...fileInput.files]));
  drop.addEventListener("dragover", (event) => { event.preventDefault(); drop.classList.add("dragging"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("dragging"));
  drop.addEventListener("drop", (event) => {
    event.preventDefault();
    drop.classList.remove("dragging");
    fileInput.value = "";
    selectFiles([...event.dataTransfer.files]);
  });
}

document.querySelectorAll("[data-upload]").forEach((item) => {
  item.addEventListener("click", () => uploadDialog(item.dataset.upload === "bulk"));
});
$("[data-close]").addEventListener("click", closeDialog);
modal.addEventListener("cancel", (event) => { event.preventDefault(); closeDialog(); });
document.addEventListener("click", (event) => {
  if (!event.target.closest(".card-tools")) closeMenus();
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !modal.open) closeMenus();
});
function resetPage() {
  page = 1;
  render();
}

search.addEventListener("input", resetPage);
[year, region, area].forEach((field) => field.addEventListener("change", resetPage));

loadContests().then(() => {
  const requested = new URLSearchParams(location.search).get("contest");
  if (!requested) return;
  const contest = contests.find((entry) => entry.id === requested);
  if (contest) showDetails(contest);
  else notify("The requested contest could not be found.");
}).catch(() => {
  status.textContent = "The archive could not be loaded.";
  const row = element("tr", "archive-empty");
  const cell = element("td");
  cell.colSpan = canManage ? 7 : 6;
  cell.append(button("Try again", "button secondary", () => location.reload()));
  row.append(cell);
  contestRows.replaceChildren(row);
});
