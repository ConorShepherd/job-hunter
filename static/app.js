"use strict";

const STORAGE_KEY = "job-hunter";
const KEY_FIELDS = ["anthropic_key", "serpapi_key"];
// Same list as SUPPORTED_COUNTRIES in google_jobs_search.py, without the duplicate "uk".
const COUNTRIES = (
  "ae ag ai ao ar as at be bf bh bi bj bo br bs bz ca cd cf cg ch ci cl cm co cr cu cv de dj dk dm do " +
  "dz ec eg es fr ga gb gh gm gr gt gy hk hn ht id in iq it jm jo jp kw lk ly ma ml mu mx my mz na ng " +
  "ni nl om pa pe ph pk pr ps pt py qa ru rw sa sg sl sn sr st sv td tg th tn tt tw ug us uy vc ve vi " +
  "vn za zm zw "
).trim().split(" ");

const $ = (id) => document.getElementById(id);
const form = $("search-form");
let jobs = [];
let running = null; // AbortController while a search is in progress

const countryName = new Intl.DisplayNames(["en"], { type: "region" });
COUNTRIES.map((code) => [countryName.of(code.toUpperCase()), code])
  .sort(([a], [b]) => a.localeCompare(b))
  .forEach(([name, code]) => $("country").add(new Option(name, code)));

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
  for (const provider of ["anthropic", "serpapi"]) $(`status-${provider}`).textContent = "";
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
  if (!$("serpapi_key").value.trim()) return ["Add your SerpApi key.", "serpapi_key"];
  return null;
}

// Pipeline progress names its internals; say the same thing in the visitor's terms.
function friendly(message) {
  const search = message.match(/^Searching \w+ for '(.*)'\.\.\.$/);
  if (search) return `Searching Google Jobs for ${search[1]}`;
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
  const details = [job.salary_text, job.created && `Posted ${job.created}`].filter(Boolean).join(" · ");
  body.append(heading, element("p", "", `${job.company}, ${job.location}`), element("p", "", job.rationale), element("p", "meta", details));
  item.append(score, body);
  return item;
}

const ORDER = {
  score: (a, b) => b.score - a.score,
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
  $("filter").value = "";
  $("sort").value = "score";
  $("results-heading").textContent = jobs.length === 0 ? "No jobs found" : jobs.length === 1 ? "1 job" : `${jobs.length} jobs`;
  $("titles").textContent = (jobs.length ? "Searched for: " : "Try a wider commute or another location. Searched for: ") + result.titles.join(", ");
  $("warnings").textContent = result.warnings.length
    ? `${result.warnings.length} ${result.warnings.length === 1 ? "search" : "searches"} failed, so some jobs may be missing. ${result.warnings[0]}` : "";
  $("controls").hidden = jobs.length === 0;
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
