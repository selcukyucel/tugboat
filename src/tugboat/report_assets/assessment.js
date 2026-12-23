"use strict";
// Every text on this page comes from a repository or a findings file. It is data:
// it reaches the page only through textContent and value, never as markup.

const core = (() => {
  const GROUPS = ["covered", "duplicate", "blocked", "proposed"];
  const DECIDED = ["accept", "decline", "defer"];
  const CHOICES = ["accept", "decline", "defer", "investigate"];
  const CHOICE_WORDS = { accept: "Select (accept)", decline: "Reject (decline)", defer: "Defer", investigate: "Investigate further" };
  const FILTERS = ["layer", "owner", "repository", "type", "status", "decision"];

  // The choice that counts: the one made on this page, else the one already saved.
  function choiceOf(item, drafts) {
    const draft = drafts[item.key];
    if (draft && draft.choice) return draft.choice;
    return item.choice === "changed" ? "" : item.choice;
  }

  function isOpen(item, drafts) {
    return (item.group === "blocked" || item.group === "proposed") && !DECIDED.includes(choiceOf(item, drafts));
  }

  function counts(items, drafts) {
    const found = { discovered: [], covered: [], duplicate: [], blocked: [], proposed: [], undecided: [] };
    for (const item of items) {
      found.discovered.push(item.key);
      found[item.group].push(item.key);
      if (isOpen(item, drafts)) found.undecided.push(item.key);
    }
    return found;
  }

  function values(item, name, drafts) {
    if (name === "repository") return item.repositories;
    if (name === "decision") return [choiceOf(item, drafts) || "none"];
    return [item[name]];
  }

  function matches(item, filters, drafts) {
    const words = (filters.search || "").toLowerCase().split(/\s+/).filter(Boolean);
    const text = [item.key, item.title, item.observation, item.owner, item.destination, item.type, item.layer, item.status]
      .concat(item.paths).join(" ").toLowerCase();
    return words.every((word) => text.includes(word))
      && FILTERS.every((name) => !filters[name] || values(item, name, drafts).includes(filters[name]));
  }

  // One count narrows the list. It never changes the other counts.
  function inCount(item, count, drafts) {
    if (!count || count === "discovered") return true;
    return count === "undecided" ? isOpen(item, drafts) : item.group === count;
  }

  function bulkRefusal(item, choice) {
    if (choice === "accept" && (item.status !== "ready" || item.group !== "proposed")) {
      return "only ready proposals can be accepted together";
    }
    return "";
  }

  function newDraft(item) {
    return { choice: "", rationale: item.rationale || "", correction: Object.assign({}, item.correction), content: null };
  }

  // Whether the reviewer changed the text or a correction, which needs a decision to go with it.
  function hasEdits(item, draft) {
    const names = ["kind", "layer", "owner", "destination"];
    return (item.editable && draft.content !== null && draft.content !== item.proposed)
      || names.some((name) => (draft.correction[name] || "") !== (item.correction[name] || ""));
  }

  function exportReview(data, drafts) {
    const decisions = [];
    const missing = [];
    const unchosen = [];
    for (const item of data.items) {
      const draft = drafts[item.key];
      if (!draft) continue;
      if (!draft.choice) {
        if (hasEdits(item, draft)) unchosen.push(item.key);
        continue;
      }
      if (!draft.rationale.trim()) missing.push(item.key);
      const row = { key: item.key, inputs: item.inputs, choice: draft.choice, rationale: draft.rationale.trim() };
      if (draft.choice !== "decline") {
        const correction = {};
        for (const [name, value] of Object.entries(draft.correction)) {
          if (value && value.trim()) correction[name] = value.trim();
        }
        row.correction = correction;
        if (item.editable && draft.content !== null && draft.content !== item.proposed) row.content = draft.content;
      }
      decisions.push(row);
    }
    return { review: { schema: "tug.review-choices/1", app: data.app, assessment: data.id, decisions }, missing, unchosen };
  }

  // Unfinished work, kept in the browser. It is never a file for the CLI.
  function pack(data, drafts) {
    const rows = {};
    for (const item of data.items) {
      if (drafts[item.key]) rows[item.key] = { inputs: item.inputs, draft: drafts[item.key] };
    }
    return { app: data.app, rows };
  }

  function unpack(data, stored) {
    const drafts = {};
    if (!stored || stored.app !== data.app || !stored.rows) return drafts;
    for (const item of data.items) {
      const row = Object.prototype.hasOwnProperty.call(stored.rows, item.key) ? stored.rows[item.key] : null;
      if (row && row.inputs === item.inputs && row.draft) drafts[item.key] = Object.assign(newDraft(item), row.draft);
    }
    return drafts;
  }

  // Resume from an exported file. A choice whose finding changed stays out.
  function importReview(data, document) {
    if (!document || document.schema !== "tug.review-choices/1" || document.app !== data.app || !Array.isArray(document.decisions)) {
      throw new Error("This file holds no choices for this application.");
    }
    const byKey = new Map(data.items.map((item) => [item.key, item]));
    const drafts = {};
    const skipped = [];
    for (const row of document.decisions) {
      const item = row && byKey.get(row.key);
      if (!item || row.inputs !== item.inputs || !CHOICES.includes(row.choice)) {
        skipped.push(String(row && row.key));
        continue;
      }
      const correction = {};
      for (const name of ["kind", "layer", "owner", "destination"]) {
        if (row.correction && typeof row.correction[name] === "string") correction[name] = row.correction[name];
      }
      drafts[item.key] = {
        choice: row.choice, rationale: String(row.rationale || ""), correction,
        content: item.editable && typeof row.content === "string" ? row.content : null,
      };
    }
    return { drafts, skipped };
  }

  // Safe to paste elsewhere: no evidence, paths, owners or proposed text.
  function summary(data, drafts) {
    const found = counts(data.items, drafts);
    const lines = [`Bootstrap assessment for ${data.app} · ${data.coverage.state} coverage`,
      Object.entries(found).map(([name, keys]) => `${name} ${keys.length}`).join(" · ")];
    for (const item of data.items) {
      lines.push(`- ${item.key} · ${item.shared_title} · ${item.type} in ${item.layer} · ${item.status} · ${choiceOf(item, drafts) || "no choice"}`);
    }
    return lines.join("\n");
  }

  return { GROUPS, DECIDED, CHOICES, CHOICE_WORDS, FILTERS, choiceOf, isOpen, counts, values, matches, inCount,
    bulkRefusal, newDraft, exportReview, importReview, pack, unpack, summary };
})();

function start(data) {
  const storeKey = "tug-assessment:" + data.id;
  const filters = {};
  const selected = new Set();
  const cards = new Map();
  let drafts = {};
  let count = "";
  try {
    drafts = core.unpack(data, JSON.parse(window.localStorage.getItem(storeKey) || "null"));
  } catch (error) {
    drafts = {};
  }

  function el(tag, props, ...children) {
    const node = document.createElement(tag);
    for (const [name, value] of Object.entries(props || {})) {
      if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
      else if (name in node) node[name] = value;
      else node.setAttribute(name, value);
    }
    for (const child of children.flat()) {
      if (child !== null && child !== undefined && child !== false) node.append(child);
    }
    return node;
  }

  const field = (label, control) => el("label", { className: "field" }, el("span", {}, label), control);
  const select = (options, value, onchange) => {
    const node = el("select", { onchange }, options.map(([key, label]) => el("option", { value: key }, label)));
    node.value = value;
    return node;
  };

  function save() {
    // Written only after the reviewer changes something. Opening the page stores nothing.
    try {
      window.localStorage.setItem(storeKey, JSON.stringify(core.pack(data, drafts)));
    } catch (error) {
      announce("This browser cannot keep your choices. Download them before you close the page.");
    }
  }

  function draftOf(item) {
    if (!drafts[item.key]) drafts[item.key] = core.newDraft(item);
    return drafts[item.key];
  }

  const status = el("p", { role: "status", "aria-live": "polite", className: "soft" });
  const announce = (text) => { status.textContent = text; };
  const shownLine = el("p", { role: "status", "aria-live": "polite", className: "soft" });
  const countBar = el("div", { className: "row" });
  const countList = el("p", { className: "soft" });
  const list = el("section", { id: "findings", "aria-label": "Findings", tabIndex: -1 });
  const exportText = el("textarea", { readOnly: true, "aria-label": "Exported choices" });
  const summaryText = el("textarea", { readOnly: true, "aria-label": "Shareable summary" });

  function visible() {
    return data.items.filter((item) => core.matches(item, filters, drafts) && core.inCount(item, count, drafts));
  }

  function update() {
    const matching = data.items.filter((item) => core.matches(item, filters, drafts));
    const found = core.counts(matching, drafts);
    for (const button of countBar.children) {
      const name = button.dataset.count;
      button.textContent = `${name} ${found[name].length}`;
      button.setAttribute("aria-pressed", String(name === count));
    }
    countList.replaceChildren();
    if (count) {
      countList.append(`${count}: `);
      found[count].forEach((key, index) => {
        countList.append(index ? ", " : "", jump(key));
      });
      if (!found[count].length) countList.append("none");
    }
    const shown = new Set(visible().map((item) => item.key));
    for (const [key, card] of cards) card.node.hidden = !shown.has(key);
    shownLine.textContent = data.items.length
      ? `Showing ${shown.size} of ${data.items.length} findings. ${selected.size} selected.`
      : "This assessment has no findings.";
    summaryText.value = core.summary(data, drafts);
    exportText.value = "";
  }

  function open(key) {
    const card = cards.get(key);
    if (!card) return;
    if (card.node.hidden) {
      clearFilters();
      announce(`Cleared the filters to show ${key}.`);
    }
    card.details.open = true;
    card.fill();
    card.summary.focus();
  }

  // Fragment navigation would take the focus away from the finding, so the link only calls open.
  const jump = (key) => el("a", { href: "#item-" + key, onclick: (event) => { event.preventDefault(); open(key); } }, key);

  function badges(item) {
    const choice = core.choiceOf(item, drafts);
    return [item.status, item.type, item.layer, core.CHOICE_WORDS[choice] || (item.choice === "changed" ? "Changed, review again" : "No choice")]
      .map((text) => el("span", { className: "badge" }, text));
  }

  function listOf(title, rows) {
    return rows.length ? [el("h4", {}, title), el("ul", {}, rows.map((row) => el("li", {}, row)))] : [];
  }

  function body(item) {
    const draft = drafts[item.key] || core.newDraft(item);
    const change = (apply) => (event) => {
      const target = draftOf(item);
      apply(target, event.target.value);
      save();
      cards.get(item.key).mark();
      update();
    };
    const evidence = item.evidence.map((e) => `${e.kind} ${e.path} ${e.lines} at ${e.revision}${e.verified ? "" : " (not verified)"}`);
    const closest = item.closest ? [`${item.closest.id} (${item.closest.layer}, ${item.closest.state}) ${item.closest.source}`] : ["No match by ID or content."];
    const parts = [
      el("p", {}, item.observation),
      el("p", { className: "soft" }, `Recommended: ${item.action} · ${item.type} in ${item.layer}${item.destination ? " · " + item.destination : ""}`),
      el("p", { className: "soft" }, `Owner: ${item.owner} · Reviewer: ${item.reviewer} · Applications: ${item.repositories.join(", ")}`),
      el("p", { className: "soft" }, item.inheritance ? `Inheritance ${item.inheritance} · adoption ${item.adoption} · enforcement ${item.enforcement}` : "No inheritance for this change."),
      listOf("Evidence", evidence.length ? evidence : ["None cited."]),
      listOf("Contrary evidence", item.contrary.length ? item.contrary : ["None recorded in this scope."]),
      listOf("Closest resource", closest.concat(item.leads.map((lead) => `Similar name only: ${lead.id} (${lead.layer}) ${lead.source}`))),
      listOf("Why", item.reasons),
      listOf("Open questions", item.questions),
      listOf("Conflicts", item.conflicts.map((c) => `${c.sources.join(" and ")}: ${c.reason}`)),
      listOf("Depends on", item.dependencies.map((d) => `${d.name}: ${d.state}${d.findings.length ? " · findings " + d.findings.join(", ") : ""}`)),
      item.blocked_by.length ? [el("h4", {}, "Waits for"), el("p", {}, item.blocked_by.flatMap((key, index) => [index ? ", " : "", jump(key)]))] : [],
      listOf("Permissions", item.permissions),
      el("h4", {}, "Lock"), el("p", {}, item.lock),
    ];
    const proposed = item.editable
      ? el("textarea", { value: draft.content === null ? item.proposed : draft.content, "aria-label": `Proposed text for ${item.key}`,
          onchange: change((d, value) => { d.content = value; }) })
      : el("pre", { tabIndex: 0 }, item.proposed || "No proposed text.");
    parts.push(el("div", { className: "compare" },
      el("div", {}, el("h4", {}, "Current"), el("pre", { tabIndex: 0 }, item.current || "Nothing yet.")),
      el("div", {}, el("h4", {}, item.editable ? "Proposed (edit here)" : "Proposed"), proposed)));

    const options = [["", item.choice && item.choice !== "changed" ? `Keep saved: ${core.CHOICE_WORDS[item.choice]}` : "No choice"]]
      .concat(core.CHOICES.map((choice) => [choice, core.CHOICE_WORDS[choice]]));
    const correct = (name) => change((d, value) => {
      d.correction[name] = value;
      // A file that was checked for another type or layer no longer applies.
      if (name === "kind" || name === "layer") {
        delete d.correction.destination;
        destination.value = "";
      }
    });
    const destination = el("input", { value: draft.correction.destination || "", placeholder: item.destination || "", onchange: correct("destination") });
    parts.push(el("fieldset", {}, el("legend", {}, "Your choice"),
      el("div", { className: "row" },
        field("Decision", select(options, draft.choice, change((d, value) => { d.choice = value; }))),
        field("Type", select([["", "Keep " + item.type], ["knowledge", "knowledge"], ["decision", "decision"], ["rule", "rule"],
          ["requirement", "requirement"], ["command", "command"], ["agent", "agent"], ["skill", "skill"]], draft.correction.kind || "", correct("kind"))),
        field("Layer", select([["", "Keep " + item.layer], ["organisation", "organisation"], ["team", "team"], ["project", "project"]],
          draft.correction.layer || "", correct("layer"))),
        field("Owner", el("input", { value: draft.correction.owner || "", placeholder: item.owner, onchange: correct("owner") })),
        field("Destination", destination)),
      field("Rationale (needed with a decision)", el("input", { value: draft.rationale, maxLength: 300, onchange: change((d, value) => { d.rationale = value; }) })),
      item.group === "blocked" || item.group === "duplicate"
        ? el("p", { className: "soft" }, "The CLI refuses to accept this while it is " + item.status + ".") : null));
    return parts.flat();
  }

  function card(item) {
    const marks = el("div", {});
    const content = el("div", {});
    let filled = false;
    const fill = () => {
      if (!filled) content.replaceChildren(...body(item).filter(Boolean));
      filled = true;
    };
    const summary = el("summary", {}, "Evidence, comparison and choice");
    const details = el("details", { ontoggle: () => { if (details.open) fill(); } }, summary, content);
    const box = el("input", {
      type: "checkbox", "aria-label": `Select ${item.key}`,
      onchange: (event) => { if (event.target.checked) selected.add(item.key); else selected.delete(item.key); update(); },
    });
    const node = el("article", { className: "item", id: "item-" + item.key, "aria-label": item.title },
      el("div", { className: "head" }, box, el("div", {}, el("h3", {}, `${item.title} · ${item.key}`), marks)), details);
    const mark = () => marks.replaceChildren(...badges(item));
    const rebuild = () => { filled = false; mark(); if (details.open) fill(); else content.replaceChildren(); };
    mark();
    cards.set(item.key, { node, details, summary, box, fill, mark, rebuild });
    return node;
  }

  // ------------------------------------------------------------ page

  const app = document.getElementById("app");
  app.append(
    el("p", {}, `${data.app} · ${data.platform} · commit ${data.revision.slice(0, 12)} · layers ${data.layers.join(", ")}`
      + (data.lock ? ` · lock ${data.lock}` : "") + ` · assessment ${data.id.slice(0, 12)}`),
    el("div", { className: "banner" }, el("strong", {}, `Coverage: ${data.coverage.state}`),
      el("ul", {}, data.coverage.notes.concat(data.problems).map((note) => el("li", {}, note)))),
    el("h2", {}, "Counts"),
    countBar,
    el("p", { className: "soft" }, "Discovered = covered + duplicate + blocked + proposed. Undecided are the open ones among blocked and proposed."),
    countList,
  );
  for (const name of ["discovered", ...core.GROUPS, "undecided"]) {
    countBar.append(el("button", { type: "button", "data-count": name, onclick: () => { count = count === name ? "" : name; update(); } }));
  }

  const search = el("input", { type: "search", oninput: (event) => { filters.search = event.target.value; update(); } });
  const controls = [field("Search (press /)", search)];
  for (const name of core.FILTERS) {
    const found = new Set();
    for (const item of data.items) for (const value of core.values(item, name, drafts)) found.add(value);
    if (name === "decision") ["none", ...core.CHOICES].forEach((value) => found.add(value));
    controls.push(field(name[0].toUpperCase() + name.slice(1),
      select([["", "All"], ...[...found].sort().map((value) => [value, value])], "", (event) => { filters[name] = event.target.value; update(); })));
  }
  controls.push(el("button", { type: "button", onclick: () => clearFilters() }, "Clear filters"));
  const filterRow = el("div", { className: "row" }, controls);
  function clearFilters() {
    for (const name of Object.keys(filters)) delete filters[name];
    for (const control of filterRow.querySelectorAll("input, select")) control.value = "";
    count = "";
    update();
  }

  let bulkChoice = "defer";
  const bulkRationale = el("input", { maxLength: 300 });
  const setSelected = (keys) => {
    selected.clear();
    for (const key of keys) selected.add(key);
    for (const [key, entry] of cards) entry.box.checked = selected.has(key);
    update();
  };
  const bulk = () => {
    // Only findings that are both selected and shown change. A hidden one stays as it is.
    const targets = visible().filter((item) => selected.has(item.key));
    if (!targets.length) return announce("Select findings that are shown first.");
    if (!bulkRationale.value.trim()) return announce("Give a rationale for the selected findings.");
    let skipped = 0;
    for (const item of targets) {
      if (core.bulkRefusal(item, bulkChoice)) { skipped += 1; continue; }
      const draft = draftOf(item);
      draft.choice = bulkChoice;
      draft.rationale = bulkRationale.value.trim();
      cards.get(item.key).rebuild();
    }
    save();
    update();
    announce(`Set ${targets.length - skipped} findings. Skipped ${skipped} that need their own review.`);
  };

  app.append(
    el("h2", {}, "Filters"), filterRow,
    el("h2", {}, "Selected findings"),
    el("div", { className: "row" },
      el("button", { type: "button", onclick: () => setSelected(visible().map((item) => item.key)) }, "Select all shown"),
      el("button", { type: "button", onclick: () => setSelected([]) }, "Clear selection"),
      field("Decision for selected", select(core.CHOICES.map((c) => [c, core.CHOICE_WORDS[c]]), bulkChoice, (event) => { bulkChoice = event.target.value; })),
      field("Rationale for selected", bulkRationale),
      el("button", { type: "button", onclick: bulk }, "Apply to selected")),
    status, shownLine, list,
  );
  for (const item of data.items) list.append(card(item));

  const exportNow = (download) => {
    const { review, missing, unchosen } = core.exportReview(data, drafts);
    if (unchosen.length) {
      open(unchosen[0]);
      announce("Choose a decision for the findings you changed: " + unchosen.join(", "));
      return;
    }
    if (missing.length) {
      open(missing[0]);
      announce("Add a rationale to: " + missing.join(", "));
      return;
    }
    if (!review.decisions.length) return announce("Make a choice first.");
    const text = JSON.stringify(review, null, 2) + "\n";
    exportText.value = text;
    if (download) {
      const link = el("a", { href: URL.createObjectURL(new Blob([text], { type: "application/json" })), download: "tugboat-review.json" });
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    }
    announce(`Exported ${review.decisions.length} choices. They are proposals until the CLI checks and you confirm them.`);
  };

  const load = el("input", {
    type: "file", accept: "application/json,.json",
    onchange: async (event) => {
      try {
        const file = event.target.files[0];
        if (!file) return;
        const result = core.importReview(data, JSON.parse(await file.text()));
        Object.assign(drafts, result.drafts);
        save();
        for (const entry of cards.values()) entry.rebuild();
        update();
        announce(`Loaded ${Object.keys(result.drafts).length} choices.` + (result.skipped.length ? ` Left out changed or unknown: ${result.skipped.join(", ")}.` : ""));
      } catch (error) {
        announce("Cannot load that file. Choose choices exported for this application.");
      }
      event.target.value = "";
    },
  });

  const command = `tug bootstrap apply-review${data.run ? " " + data.run : ""} --review tugboat-review.json`;
  app.append(
    el("h2", {}, "Export your choices"),
    el("p", {}, "Nothing here changes a repository, publishes or approves. Check and save the choices in Terminal."),
    el("p", {}, "Run ", el("code", {}, command), ". Add --findings FILE if the report used one. It previews, then asks for --confirm."),
    el("div", { className: "row" },
      el("button", { type: "button", onclick: () => exportNow(true) }, "Download choices"),
      el("button", { type: "button", onclick: () => exportNow(false) }, "Show choices as text"),
      el("button", {
        type: "button",
        onclick: () => {
          drafts = {};
          try { window.localStorage.removeItem(storeKey); } catch (error) { /* Nothing was kept. */ }
          for (const entry of cards.values()) entry.rebuild();
          update();
          announce("Removed the choices made on this page.");
        },
      }, "Forget page choices"),
      field("Resume from exported choices", load)),
    exportText,
    el("h2", {}, "Shareable summary"),
    el("p", { className: "soft" }, "Holds no evidence, paths, owners or proposed text. Read the titles before you share it."),
    summaryText,
  );

  document.addEventListener("keydown", (event) => {
    if (event.key === "/" && !/^(INPUT|TEXTAREA|SELECT)$/.test(event.target.tagName)) {
      event.preventDefault();
      search.focus();
    }
  });
  update();
}

if (typeof module !== "undefined") module.exports = core;
if (typeof document !== "undefined") start(JSON.parse(document.getElementById("assessment").textContent));
