"use strict";

const STORAGE_KEY = "job-hunter";
const KEY_FIELDS = ["anthropic_key", "adzuna_app_id", "adzuna_app_key", "serpapi_key"];
const COUNTRIES = {
  au: ["Australia", "AUD"], at: ["Austria", "EUR"], be: ["Belgium", "EUR"], br: ["Brazil", "BRL"],
  ca: ["Canada", "CAD"], fr: ["France", "EUR"], de: ["Germany", "EUR"], in: ["India", "INR"],
  it: ["Italy", "EUR"], mx: ["Mexico", "MXN"], nl: ["Netherlands", "EUR"], nz: ["New Zealand", "NZD"],
  pl: ["Poland", "PLN"], sg: ["Singapore", "SGD"], za: ["South Africa", "ZAR"], es: ["Spain", "EUR"],
  ch: ["Switzerland", "CHF"], gb: ["United Kingdom", "GBP"], us: ["United States", "USD"],
};
const SOURCES = { adzuna: "Adzuna", google_jobs: "Google Jobs" };

const $ = (id) => document.getElementById(id);
const form = $("search-form");
let jobs = [];
let country = "";
let running = null; // AbortController while a search is in progress

for (const [code, [name]] of Object.entries(COUNTRIES)) $("country").add(new Option(name, code));

/* Remembered keys and preferences: this browser only. */

function savedFields() {
  return [...form.elements].filter((field) => field.name && field.type !== "file");
}

function save() {
  try {
    if (!$("remember").checked) {
      localStorage.removeItem(STORAGE_KEY);
    } else {
      const values = {};
      for (const field of savedFields()) values[field.name] = field.type === "checkbox" ? field.checked : field.value;
      localStorage.setItem(STORAGE_KEY, JSON.stringify(values));
    }
  } catch { /* storage is blocked; the page still works without it */ }
  $("forget").hidden = !$("remember").checked;
}

function restore() {
  let values = null;
  try { values = JSON.parse(localStorage.getItem(STORAGE_KEY)); } catch { /* blocked or corrupt */ }
  if (!values) return;
  for (const field of savedFields()) {
    if (!(field.name in values)) continue;
    if (field.type === "checkbox") field.checked = values[field.name]; else field.value = values[field.name];
  }
  $("remember").checked = true;
  $("forget").hidden = false;
}

function forget() {
  $("remember").checked = false;
  save();
  for (const name of KEY_FIELDS) $(name).value = "";
  clearStatuses();
}

/* Checking keys */

function clearStatuses() {
  for (const provider of ["anthropic", "adzuna", "serpapi"]) $(`status-${provider}`).textContent = "";
}

async function errorFrom(response) {
  try { return (await response.json()).error; } catch { return "Something went wrong. Please try again."; }
}

async function checkKeys() {
  showError("");
  clearStatuses();
  const keys = Object.fromEntries(KEY_FIELDS.map((name) => [name, $(name).value.trim()]));
  if (!Object.values(keys).some(Boolean)) return showError("Enter a key first.");
  $("check-keys").disabled = true;
  $("check-keys").textContent = "Checking...";
  try {
    const response = await fetch("/api/check-keys", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(keys),
    });
    if (!response.ok) return showError(await errorFrom(response));
    for (const [provider, { ok, message }] of Object.entries(await response.json())) {
      const status = $(`status-${provider}`);
      status.textContent = message;
      status.className = `status ${ok ? "good" : "bad"}`;
    }
  } catch {
    showError("Could not reach the site. Check your connection and try again.");
  } finally {
    $("check-keys").disabled = false;
    $("check-keys").textContent = "Check my keys";
  }
}

/* Searching */

function showError(message) {
  $("error").textContent = message;
  $("error").hidden = !message;
}

function showProgress(message) {
  $("progress").textContent = message;
  $("progress").hidden = !message;
}

function setRunning(controller) {
  running = controller;
  $("search").disabled = Boolean(controller);
  $("cancel").hidden = !controller;
}

function problemWithForm() {
  if (!$("cv").files.length) return ["Choose your CV first.", "cv"];
  if ($("cv").files[0].size > 5 * 1024 * 1024) return ["That CV is over 5 MB. Choose a smaller PDF.", "cv"];
  if (!$("anthropic_key").value.trim()) return ["Add your Anthropic key.", "anthropic_key"];
  const id = $("adzuna_app_id").value.trim(), key = $("adzuna_app_key").value.trim();
  if (Boolean(id) !== Boolean(key)) return ["Adzuna needs both the app ID and the app key.", id ? "adzuna_app_key" : "adzuna_app_id"];
  if (!id && !$("serpapi_key").value.trim()) return ["Add keys for Adzuna, SerpApi, or both.", "adzuna_app_id"];
  return null;
}

// Pipeline progress names its internals; say the same thing in the visitor's terms.
function friendly(message) {
  const search = message.match(/^Searching (\w+?)Source for '(.*)'\.\.\.$/);
  if (search) return `Searching ${search[1] === "Adzuna" ? "Adzuna" : "Google Jobs"} for ${search[2]}`;
  const scoring = message.match(/(\d+) new to score/);
  if (scoring) return `Scoring ${scoring[1]} jobs against your CV`;
  return /^(Extracted|Using|Warning)/.test(message) ? null : message;
}

async function* lines(stream) {
  const reader = stream.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    const parts = (buffer + value).split("\n");
    buffer = parts.pop();
    yield* parts;
  }
}

async function search(event) {
  event.preventDefault();
  if (running) return;
  showError("");
  const problem = problemWithForm();
  if (problem) {
    showError(problem[0]);
    $(problem[1]).focus();
    return;
  }
  save();
  $("results").hidden = true;
  const controller = new AbortController();
  setRunning(controller);
  showProgress("Sending your CV");
  let finished = false;
  try {
    const response = await fetch("/api/search", { method: "POST", body: new FormData(form), signal: controller.signal });
    if (!response.ok) return showError(await errorFrom(response));
    for await (const line of lines(response.body)) {
      const update = JSON.parse(line);
      if (update.type === "progress") {
        const text = friendly(update.message);
        if (text) showProgress(text);
      } else {
        finished = true;
        if (update.type === "error") showError(update.message); else showResults(update);
      }
    }
    if (!finished) showError("The search was cut off before it finished. Please try again.");
  } catch (error) {
    if (error.name !== "AbortError") showError("The connection dropped. Please try again.");
  } finally {
    showProgress("");
    setRunning(null);
  }
}

/* Results. Listings are third-party text, so they only ever go in through textContent. */

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function salary(job) {
  if (!job.salary_min && !job.salary_max) return "";
  const currency = COUNTRIES[country]?.[1];
  const format = new Intl.NumberFormat(undefined, currency
    ? { style: "currency", currency, maximumFractionDigits: 0 } : { maximumFractionDigits: 0 });
  if (!job.salary_max) return `From ${format.format(job.salary_min)}`;
  if (!job.salary_min) return `Up to ${format.format(job.salary_max)}`;
  return job.salary_min === job.salary_max ? format.format(job.salary_min)
    : `${format.format(job.salary_min)} to ${format.format(job.salary_max)}`;
}

function posted(job) {
  if (!/^\d{4}-\d\d-\d\d/.test(job.created)) return job.created ? `Posted ${job.created}` : "";
  return `Posted ${new Date(job.created).toLocaleDateString(undefined, { day: "numeric", month: "short" })}`;
}

function jobItem(job) {
  const item = element("li", "job");
  const score = element("div", "score", job.score);
  score.setAttribute("aria-label", `Match score ${job.score} out of 100`);
  score.setAttribute("role", "img");
  const body = element("div");
  const heading = element("h3");
  if (/^https?:\/\//i.test(job.url)) {
    const link = element("a", "", job.title);
    link.href = job.url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    heading.append(link);
  } else {
    heading.textContent = job.title;
  }
  const details = [salary(job), posted(job), SOURCES[job.source]].filter(Boolean).join(" · ");
  body.append(heading, element("p", "", `${job.company}, ${job.location}`), element("p", "", job.rationale), element("p", "meta", details));
  item.append(score, body);
  return item;
}

const ORDER = {
  score: (a, b) => b.score - a.score,
  salary: (a, b) => (b.salary_max || b.salary_min || 0) - (a.salary_max || a.salary_min || 0),
  company: (a, b) => a.company.localeCompare(b.company),
};

function renderJobs() {
  const query = $("filter").value.trim().toLowerCase();
  const shown = jobs
    .filter((job) => `${job.title} ${job.company} ${job.location}`.toLowerCase().includes(query))
    .sort(ORDER[$("sort").value]);
  $("jobs").replaceChildren(...shown.map(jobItem));
  $("no-match").hidden = shown.length > 0 || jobs.length === 0;
}

function showResults(result) {
  jobs = result.jobs;
  country = result.country;
  $("filter").value = "";
  $("sort").value = "score";
  $("results-heading").textContent = jobs.length === 0 ? "No jobs found" : jobs.length === 1 ? "1 job" : `${jobs.length} jobs`;
  $("titles").textContent = (jobs.length ? "Searched for: " : "Try a wider commute or a lower salary. Searched for: ") + result.titles.join(", ");
  $("warnings").textContent = result.warnings.length
    ? `${result.warnings.length} ${result.warnings.length === 1 ? "search" : "searches"} failed, so some jobs may be missing. ${result.warnings[0]}` : "";
  $("controls").hidden = jobs.length === 0;
  $("adzuna-label").hidden = !jobs.some((job) => job.source === "adzuna");
  renderJobs();
  $("results").hidden = false;
  $("results-heading").focus();
}

form.addEventListener("submit", search);
form.addEventListener("change", save);
$("cv").addEventListener("change", () => { $("cv-name").textContent = $("cv").files[0]?.name || "Choose a PDF"; });
$("check-keys").addEventListener("click", checkKeys);
$("forget").addEventListener("click", forget);
$("cancel").addEventListener("click", () => running?.abort());
$("filter").addEventListener("input", renderJobs);
$("sort").addEventListener("change", renderJobs);
restore();
