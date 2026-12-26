"use strict";

const STORAGE_KEY = "job-hunter";
const SEEN_KEY = "job-hunter-seen";
const MAX_SEEN = 5000; // a few hundred KB, well inside the browser's limit for one site
const AI_NAMES = { anthropic: "Anthropic", google: "Google", openai: "OpenAI" };
const KEY_FIELDS = [...Object.keys(AI_NAMES).map((provider) => `${provider}_key`), "serpapi_key"];
// SUPPORTED_COUNTRIES in google_jobs_search.py and adzuna_search.py together, without the duplicate "uk".
const COUNTRIES = (
  "ae ag ai ao ar as at au be bf bh bi bj bo br bs bz ca cd cf cg ch ci cl cm co cr cu cv de dj dk dm do " +
  "dz ec eg es fr ga gb gh gm gr gt gy hk hn ht id in iq it jm jo jp kw lk ly ma ml mu mx my mz na ng " +
  "ni nl nz om pa pe ph pk pl pr ps pt py qa ru rw sa sg sl sn sr st sv td tg th tn tt tw ug us uy vc ve vi " +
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

/* Jobs from earlier searches: this browser only, so the page can say which ones are new. */

// Not the job id: Google Jobs can give the same job a different id in each search.
function fingerprint(job) {
  const location = job.location.replace(/\(\+\d+ others?\)/i, "");
  return [job.title, job.company, location].map((text) => text.toLowerCase().replace(/\s+/g, " ").trim()).join("|");
}

function seenJobs() {
  try {
    const seen = JSON.parse(localStorage.getItem(SEEN_KEY));
    return Array.isArray(seen) ? seen : [];
  } catch { return []; /* blocked or corrupt */ }
}

// Sets isNew on each job, then remembers them all. Returns false if there was nothing to compare with.
function markNewJobs() {
  const earlier = seenJobs();
  const found = new Set(jobs.map(fingerprint));
  if (earlier.length) {
    const seen = new Set(earlier);
    for (const job of jobs) job.isNew = !seen.has(fingerprint(job));
  }
  try {
    // Jobs that keep appearing move to the end, so the oldest are the ones dropped.
    const all = [...earlier.filter((key) => !found.has(key)), ...found];
    if (all.length) localStorage.setItem(SEEN_KEY, JSON.stringify(all.slice(-MAX_SEEN)));
  } catch { /* storage is blocked or full; the next search just has less to compare with */ }
  showForgetSeen();
  return earlier.length > 0;
}

function showForgetSeen() {
  $("forget-seen").hidden = seenJobs().length === 0;
}

function forgetSeen() {
  try { localStorage.removeItem(SEEN_KEY); } catch { /* blocked, so nothing was saved */ }
  for (const job of jobs) delete job.isNew;
  showNewCount(false);
  renderJobs();
  showForgetSeen();
  $("forget-seen-done").textContent = "Forgotten.";
}

/* Choosing an AI provider */

function showAiKey() {
  for (const provider of Object.keys(AI_NAMES)) $(`field-${provider}`).hidden = provider !== $("ai_provider").value;
}

// Only the chosen provider's key leaves the browser, even if others are remembered. The server uses the one it gets.
function isUnused(name) {
  return name === "ai_provider" || Object.keys(AI_NAMES).some((provider) => name === `${provider}_key` && provider !== $("ai_provider").value);
}

function searchData() {
  const data = new FormData(form);
  for (const name of [...data.keys()]) if (isUnused(name)) data.delete(name);
  return data;
}

/* Checking keys */

function clearStatuses() {
  for (const provider of [...Object.keys(AI_NAMES), "serpapi"]) $(`status-${provider}`).textContent = "";
}

async function errorFrom(response) {
  try { return (await response.json()).error; } catch { return "Something went wrong. Please try again."; }
}

async function checkKeys() {
  showError("");
  clearStatuses();
  const keys = Object.fromEntries(KEY_FIELDS.filter((name) => !isUnused(name)).map((name) => [name, $(name).value.trim()]));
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

// "New Zealand" typed as the location means the country, so pick it in the list, where the visitor can see it.
function moveTypedCountry() {
  const typed = $("location").value.trim().toLowerCase();
  const match = typed && [...$("country").options].find((option) => option.value && option.text.toLowerCase() === typed);
  if (!match || ($("country").value && $("country").value !== match.value)) return;
  $("country").value = match.value;
  $("location").value = "";
}

function searchedPlace({ location, country }) {
  const name = country && countryName.of(country === "uk" ? "GB" : country.toUpperCase());
  return location && name && !location.toLowerCase().includes(name.toLowerCase()) ? `${location}, ${name}` : location || name;
}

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
  const provider = $("ai_provider").value;
  if (!$(`${provider}_key`).value.trim()) return [`Add your ${AI_NAMES[provider]} key.`, `${provider}_key`];
  return null;
}

// Pipeline progress names its internals; say the same thing in the visitor's terms.
function friendly(message) {
  const search = message.match(/^Searching (\w+) for '(.*)'\.\.\.$/);
  if (search) return `Searching ${search[1].includes("Adzuna") ? "Adzuna" : "Google Jobs"} for ${search[2]}`;
  return /^(Extracted|Using|Warning)|already scored/.test(message) ? null : message;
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
  moveTypedCountry();
  save();
  $("results").hidden = true;
  const controller = new AbortController();
  setRunning(controller);
  showProgress("Sending your CV");
  let finished = false;
  try {
    const response = await fetch("/api/search", { method: "POST", body: searchData(), signal: controller.signal });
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

// Google Jobs says "3 days ago"; Adzuna gives a timestamp.
function postedText(created) {
  return /^\d{4}-\d\d-\d\dT/.test(created)
    ? new Date(created).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) : created;
}

// Adzuna's terms require this label and link on each of its listings, at least 116 by 23 pixels.
function adzunaLabel() {
  const link = element("a", "adzuna", "Jobs by Adzuna");
  link.href = "https://www.adzuna.co.uk";
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function jobItem(job) {
  const item = element("li", job.isNew === false ? "job seen" : "job");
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
  if (job.isNew) heading.append(" ", element("span", "badge", "New"));
  const details = [job.isNew === false && "Seen before", job.salary_text, job.created && `Posted ${postedText(job.created)}`].filter(Boolean).join(" · ");
  body.append(heading, element("p", "", `${job.company}, ${job.location}`), element("p", "", job.rationale), element("p", "meta", details));
  if (job.source === "adzuna") body.append(adzunaLabel());
  item.append(score, body);
  return item;
}

const ORDER = {
  new: (a, b) => Boolean(b.isNew) - Boolean(a.isNew) || b.score - a.score,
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

function showNewCount(compared) {
  const count = jobs.filter((job) => job.isNew).length;
  $("new-count").textContent = !compared || jobs.length === 0 ? ""
    : count === 0 ? "Nothing new since your earlier searches in this browser."
    : `${count} new since your earlier searches in this browser.`;
  $("sort-new").disabled = !compared;
  $("sort").value = compared ? "new" : "score";
}

function showResults(result) {
  jobs = result.jobs;
  showNewCount(markNewJobs());
  $("forget-seen-done").textContent = "";
  $("filter").value = "";
  $("results-heading").textContent = jobs.length === 0 ? "No jobs found" : jobs.length === 1 ? "1 job" : `${jobs.length} jobs`;
  $("titles").textContent = (jobs.length ? "Searched for: " : "Try a wider commute or another location. Searched for: ") + result.titles.join(", ");
  $("place").textContent = `Searched in: ${searchedPlace(result)}`;
  $("warnings").textContent = result.warnings.length
    ? `Some jobs may be missing (${result.warnings.length} ${result.warnings.length === 1 ? "problem" : "problems"}). First problem: ${result.warnings[0]}` : "";
  $("controls").hidden = jobs.length === 0;
  renderJobs();
  $("results").hidden = false;
  $("results-heading").focus();
}

form.addEventListener("submit", search);
$("location").addEventListener("change", moveTypedCountry); // before the form's own listener saves
$("ai_provider").addEventListener("change", showAiKey);
form.addEventListener("change", save);
$("cv").addEventListener("change", () => { $("cv-name").textContent = $("cv").files[0]?.name || "Choose a PDF"; });
$("check-keys").addEventListener("click", checkKeys);
$("forget").addEventListener("click", forget);
$("forget-seen").addEventListener("click", forgetSeen);
$("cancel").addEventListener("click", () => running?.abort());
$("filter").addEventListener("input", renderJobs);
$("sort").addEventListener("change", renderJobs);
restore();
showAiKey();
showForgetSeen();
